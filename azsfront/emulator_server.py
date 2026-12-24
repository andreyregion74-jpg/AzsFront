"""Стенд-имитатор ТРК для сторонней системы управления АЗС.

Имитатор слушает COM-порт (пара виртуальных портов com0com или реальный USB–RS-485) или TCP-порт
и отвечает как колонка. Каждый принятый пакет проверяется по нашему пониманию протокола:
так настоящий драйвер чужой программы подтверждает (или опровергает) упаковку и контрольную сумму.

Запуск:
  python -m azsfront.emulator_server --protocol topaz20 --listen COM11 --addrs 1,2
  python -m azsfront.emulator_server --protocol iskra   --listen tcp://0.0.0.0:4001 --addrs 1,2
  python -m azsfront.emulator_server --protocol pde     --listen COM6 --addrs 1,2,3,4 --products 2,1
  python -m azsfront.emulator_server --protocol livny   --listen COM4 --addrs 1,2,3,4,5      (4800 8S1, с эхо запроса)
  python -m azsfront.emulator_server --protocol ccnet   --listen tcp://127.0.0.1:4010                 (купюроприёмник)
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from datetime import datetime
from decimal import Decimal

from .cashin import ccnet
from .cashin.emul import HELP as CCNET_HELP, CcnetEmulator
from .emulator import make_emulator
from .protocols import iskra as isk
from .protocols import livny as lv
from .protocols import pde
from .protocols import topaz20 as tz
from .protocols.common import ProtocolError


def hexs(b: bytes) -> str:
    return " ".join(f"{x:02X}" for x in b)


class FrameSplitter:
    """Режет поток байт на пакеты запросов своего протокола и проверяет их."""

    def __init__(self, protocol: str):
        self.protocol = protocol
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[bytes, str]]:
        """-> [(пакет, '' если корректен, иначе описание ошибки)]."""
        self.buf += data
        out = []
        while True:
            frame = self._next()
            if frame is None:
                break
            out.append(frame)
        return out

    def _next(self):
        b = self.buf
        if self.protocol == "pde":
            if not hasattr(self, "_pde_out"):
                self._pde_out = []
            if not self._pde_out:
                frames, rest = pde.split(b)
                b[:] = rest
                self._pde_out = [(raw, err) for raw, _, err in frames]
            return self._pde_out.pop(0) if self._pde_out else None
        if self.protocol == "livny":
            i = b.find(lv.HEAD)
            if i < 0:
                b.clear()
                return None
            del b[:i]
            if len(b) < 3:
                return None
            try:
                need = lv.request_len(chr(b[2]))
            except ProtocolError:
                bad = bytes(b[:1])
                del b[:1]
                return bad, "неизвестная команда Ливны"
            if len(b) < need:
                return None
            raw = bytes(b[:need])
            del b[:need]
            try:
                lv.Request.decode(raw)
                return raw, ""
            except ProtocolError as e:
                return raw, f"{e} (ждали КС {lv.checksum(raw[:-2]):02X}, пришло {raw[-2]:02X})"
        if self.protocol == "iskra":
            i = b.find(isk.SOH)
            if i < 0:
                b.clear()
                return None
            del b[:i]
            if len(b) < isk.FRAME_LEN:
                return None
            raw = bytes(b[:isk.FRAME_LEN])
            del b[:isk.FRAME_LEN]
            try:
                isk.Frame.decode(raw)
                return raw, ""
            except ProtocolError as e:
                crc = 0
                for x in raw[1:22]:
                    crc ^= x
                return raw, f"{e} (ждали CRC {crc:02X}, пришло {raw[22]:02X})"
        # протокол 2.0: [DEL] START ... ETX ETX CS
        while b and b[0] == tz.DEL:
            del b[0]
        if not b:
            return None
        if not (b[0] == tz.STX or tz.BEL <= b[0] <= 0x14):
            bad = bytes(b[:1])
            del b[:1]
            return bad, "мусор вне пакета"
        for j in range(1, len(b) - 2):
            if b[j] == tz.ETX and b[j + 1] == tz.ETX:
                raw = bytes(b[:j + 3])
                del b[:j + 3]
                body = bytearray()
                errors = []
                k = 1
                while k < j:
                    x = raw[k]
                    if k + 1 >= j or raw[k + 1] != tz.comp(x):
                        errors.append(f"байт {k}: {x:02X} без верного дополнения")
                        break
                    body.append(x)
                    k += 2
                want = tz.checksum(bytes(body))
                if raw[-1] != want:
                    errors.append(f"CS: по нашей формуле {want:02X}, пришло {raw[-1]:02X}")
                return raw, "; ".join(errors)
        return None


class Bench:
    def __init__(self, protocol: str, listen: str, addrs: list[int], flow: str = "1.5", log=print,
                 serial_params: dict | None = None, currency_decimals: int = 2, **emu_kw):
        self.protocol = protocol
        self.listen = listen
        self.emu = make_emulator(protocol, addrs, currency_decimals=currency_decimals, volume_mode="remaining",
                                 **emu_kw)
        for n in self.emu.nozzles.values():
            n.flow = Decimal(flow)
        self.split = FrameSplitter(protocol)
        self.log = log
        self.serial_params = serial_params or {}
        self.stats = {"ok": 0, "bad": 0}
        self._stop = threading.Event()
        self.file = None
        self.link = True          # False — «обрыв линии»: запросы не доходят до колонки, ответов нет
        self.state_file = None    # json с суммарниками, чтобы перезапуск стенда не откатывал счётчики

    def load_state(self, path: str) -> None:
        self.state_file = path
        try:
            with open(path, encoding="utf-8") as f:
                data = json.loads(f.read())
        except (OSError, ValueError):
            return
        for a, v in data.items():
            n = self.emu.nozzles.get(int(a))
            if n:
                n.total_l, n.total_rub = Decimal(v["total_l"]), Decimal(v["total_rub"])
                if "hoses" in v and hasattr(n, "totals"):
                    n.totals.update({int(h): Decimal(t) for h, t in v["hoses"].items()})
                if "transaction" in v:
                    n.transaction = int(v["transaction"])

    def save_state(self) -> None:
        if not self.state_file:
            return
        data = {str(a): {"total_l": str(n.total_l), "total_rub": str(n.total_rub)} for a, n in self.emu.nozzles.items()}
        for a, n in self.emu.nozzles.items():
            if hasattr(n, "totals"):
                data[str(a)]["hoses"] = {str(h): str(t) for h, t in n.totals.items()}
                data[str(a)]["transaction"] = n.transaction   # колонка помнит номер транзакции после выключения
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def watch_commands(self, path: str) -> None:
        """Команды стенду из файла (для автоматических проверок): lift N, hang N, cut, link, preset N литры.
        Файл читается и очищается каждые 0,3 с."""
        def loop():
            while not self._stop.is_set():
                time.sleep(0.3)
                try:
                    with open(path, "r+", encoding="utf-8") as f:
                        lines = f.read().splitlines()
                        f.seek(0)
                        f.truncate()
                except OSError:
                    continue
                for line in lines:
                    w = line.split()
                    if not w:
                        continue
                    self.command(line)
        threading.Thread(target=loop, daemon=True).start()

    def command(self, line: str) -> None:
        self._log(f"{datetime.now():%H:%M:%S.%f}"[:-3] + f"  == команда стенду: {line}")
        try:
            self._command(line.split())
        except Exception as e:  # noqa: BLE001
            self._log(f"   ошибка команды: {e}")

    def _command(self, w: list[str]) -> None:
        if w[0] == "lift":
            self.emu.lift(int(w[1]), *[int(x) for x in w[2:3]])
        elif w[0] == "hang":
            self.emu.hang(int(w[1]))
        elif w[0] == "cut":
            self.set_link(False)
        elif w[0] == "link":
            self.set_link(True)
        elif w[0] == "preset":
            self.emu.bmu_preset(int(w[1]), Decimal(w[2]))

    def _about(self) -> str:
        return f", рукава {sorted(self.emu.nozzles)}"

    def set_link(self, on: bool) -> None:
        self.link = on
        self._log(f"{datetime.now():%H:%M:%S.%f}"[:-3] + ("  == СВЯЗЬ ВОССТАНОВЛЕНА" if on else "  == ОБРЫВ СВЯЗИ"))

    def _log(self, text: str) -> None:
        self.log(text)
        if self.file:
            self.file.write(text + "\n")

    def handle_bytes(self, data: bytes, send) -> None:
        if not self.link:
            return
        for raw, err in self.split.feed(data):
            if err:
                self.stats["bad"] += 1
                self._log(f"{datetime.now():%H:%M:%S.%f}"[:-3] + f"  !! {hexs(raw)}   ← {err}")
                continue
            self.stats["ok"] += 1
            ans = self.emu.handle(raw)
            for note in getattr(self.emu, "notes", [])[:]:
                self._log(f"{datetime.now():%H:%M:%S.%f}"[:-3] + f"  ** {note}")
            if hasattr(self.emu, "notes"):
                self.emu.notes.clear()
            if self.protocol == "pde" and self._pde_quiet(raw, ans):
                if ans:
                    send(ans)
                continue
            self._log(f"{datetime.now():%H:%M:%S.%f}"[:-3] + f"  <- {hexs(raw)}\n" + " " * 14 +
                     f"-> {hexs(ans) if ans else '(нет ответа)'}")
            if ans:
                send(ans)

    @staticmethod
    def _pde_quiet(raw: bytes, ans: bytes) -> bool:
        """Опрос «нечего сказать» и подтверждения не пишем в журнал — их десятки в секунду."""
        if len(raw) == 4 and raw[3] == pde.ACK and not ans:
            return True
        return len(raw) == 4 and raw[3] == pde.ENQ and (not ans or (len(ans) == 4 and ans[3] == pde.CAN))

    def run(self) -> None:
        if self.listen.lower().startswith("tcp://"):
            self._run_tcp()
        else:
            self._run_serial()

    def stop(self) -> None:
        self._stop.set()

    def _run_serial(self) -> None:
        import serial
        p = {"topaz20": dict(baudrate=4800, bytesize=7, parity="E", stopbits=2),
             "iskra": dict(baudrate=9600, bytesize=8, parity="N", stopbits=1),
             "pde": dict(baudrate=9600, bytesize=7, parity="E", stopbits=2),
             "livny": dict(baudrate=4800, bytesize=8, parity="S", stopbits=1),
             "ccnet": dict(baudrate=9600, bytesize=8, parity="N", stopbits=1)}[self.protocol]
        p.update(self.serial_params)
        port = serial.Serial(self.listen, p["baudrate"], bytesize=p["bytesize"], parity=p["parity"],
                             stopbits=p["stopbits"], timeout=0.02)
        self._log(f"Слушаю {self.listen}: {p['baudrate']} {p['bytesize']}{p['parity']}{p['stopbits']}, "
                 f"протокол {self.protocol}{self._about()}")
        try:
            while not self._stop.is_set():
                # отвечаем сразу по приходу кадра: ждём первый байт, затем забираем то, что уже в буфере
                # (read(256) с таймаутом добавлял ~20+ мс задержки — система управления ждёт ответ ≤100 мс)
                data = port.read(1)
                if data and port.in_waiting:
                    data += port.read(port.in_waiting)
                if data:
                    self.handle_bytes(data, port.write)
        finally:
            port.close()

    def _run_tcp(self) -> None:
        host, port = self.listen[6:].rsplit(":", 1)
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, int(port)))
        srv.listen(1)
        srv.settimeout(0.5)
        self._log(f"Слушаю TCP {host}:{port}, протокол {self.protocol}{self._about()}")
        while not self._stop.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            self._log(f"Подключилась СУ с {addr[0]}:{addr[1]}")
            conn.settimeout(0.2)
            with conn:
                while not self._stop.is_set():
                    try:
                        data = conn.recv(256)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not data:
                        break
                    self.handle_bytes(data, conn.sendall)
            self._log("СУ отключилась")
        srv.close()


class CashinBench(Bench):
    """Стенд-имитатор купюроприёмника: те же порт, журнал и файл команд, но вместо рукавов ТРК — купюры."""

    def __init__(self, listen: str, log=print, serial_params: dict | None = None):
        self.protocol, self.listen, self.log = "ccnet", listen, log
        self.emu = CcnetEmulator()
        self.serial_params = serial_params or {}
        self.stats = {"ok": 0, "bad": 0}
        self._stop = threading.Event()
        self.file = self.state_file = None
        self.link = True
        self._buf = bytearray()
        self._last: tuple = ()

    def _about(self) -> str:
        return ""

    def _command(self, w: list[str]) -> None:
        self.emu.command(" ".join(w))

    def handle_bytes(self, data: bytes, send) -> None:
        self._buf += data
        while (raw := ccnet.split_frame(self._buf)) is not None:
            ans = self.emu.handle(raw)
            if raw != ccnet.ACK_FRAME and (raw, ans) != self._last:     # одинаковый опрос — один раз в журнал
                self._last = (raw, ans)
                self._log(f"{datetime.now():%H:%M:%S.%f}"[:-3] + f"  <- {hexs(raw)}\n" + " " * 14 +
                          f"-> {hexs(ans) if ans else '(нет ответа)'}")
            if ans:
                send(ans)


def cashin_gui(bench: CashinBench) -> None:
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication, QGridLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

    class Bridge(QObject):
        line = Signal(str)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = QWidget()
    win.setWindowTitle(f"Стенд-имитатор купюроприёмника — {bench.listen}")
    win.resize(900, 600)
    lay = QVBoxLayout(win)
    grid = QGridLayout()
    commands = [(f"{v} ₽", f"insert {v}") for v in bench.emu.types.values()] + [
        ("Поддельная", "fake"), ("Замятие", "jam"), ("Замятие устранено", "clear"), ("Снять кассету", "cassette out"),
        ("Кассета полна", "cassette full"), ("Кассета на месте", "cassette in"), ("Выключить питание", "power off"),
        ("Включить питание", "power on"), ("Оборвать связь", "cut"), ("Восстановить связь", "link"),
        ("Потерять 3 ответа", "lose 3")]
    for i, (text, command) in enumerate(commands):
        b = QPushButton(text)
        b.clicked.connect(lambda _=False, c=command: bench.command(c))
        grid.addWidget(b, i // 8, i % 8)
    lay.addLayout(grid)
    state = QLabel()
    lay.addWidget(state)
    log = QPlainTextEdit()
    log.setReadOnly(True)
    log.setFont(QFont("Consolas", 9))
    log.setMaximumBlockCount(20000)
    lay.addWidget(log, 1)
    br = Bridge()
    br.line.connect(log.appendPlainText)
    bench.log = br.line.emit
    timer = QTimer()
    timer.timeout.connect(lambda: state.setText(
        f"Состояние {bench.emu.fault or bench.emu.state:02X}   в кассете {len(bench.emu.cassette)} шт., "
        f"{sum(bench.emu.cassette)} ₽   возвращено {len(bench.emu.returned)}"
        + ("" if bench.emu.link else "   СВЯЗЬ ОБОРВАНА") + ("" if bench.emu.powered else "   ПИТАНИЯ НЕТ")))
    timer.start(300)
    threading.Thread(target=lambda: _safe_run(bench), daemon=True).start()
    win.show()
    app.exec()
    bench.stop()


def gui(bench: Bench) -> None:
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit,
                                   QPushButton, QVBoxLayout, QWidget)

    class Bridge(QObject):
        line = Signal(str)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    br = Bridge()
    win = QMainWindow()
    win.setWindowTitle(f"Стенд-имитатор ТРК — {bench.protocol} — {bench.listen}")
    win.resize(1100, 700)
    host = QWidget()
    lay = QVBoxLayout(host)
    grid = QGridLayout()
    labels = {}
    for i, (addr, n) in enumerate(sorted(bench.emu.nozzles.items())):
        # PDE: адрес строки — сторона колонки (ТРК), рукава — кнопки в строке; у других протоколов — адрес рукава
        grid.addWidget(QLabel(f"<b>ТРК {addr}</b>" if bench.protocol == "pde" else f"<b>Рукав {addr}</b>"), i, 0)
        lab = QLabel()
        lab.setFont(QFont("Consolas", 10))
        labels[addr] = lab
        grid.addWidget(lab, i, 1)
        if bench.protocol == "pde":
            for k, hose in enumerate(sorted(bench.emu.products)):
                b = QPushButton(f"Рукав {hose} (код {bench.emu.products[hose]}): снять/повесить")
                b.clicked.connect(lambda _=False, a=addr, h=hose: (bench.emu.hang(a) if bench.emu.nozzles[a].nozzle_up
                                                                   else bench.emu.lift(a, h)))
                grid.addWidget(b, i, 2 + k)
            continue
        b = QPushButton("Снять / повесить кран")
        b.clicked.connect(lambda _=False, a=addr: (bench.emu.hang if bench.emu.nozzles[a].nozzle_up
                                                    else bench.emu.lift)(a))
        grid.addWidget(b, i, 2)
        b2 = QPushButton("Доза с пульта 5 л")
        b2.clicked.connect(lambda _=False, a=addr: bench.emu.bmu_preset(a, Decimal(5)))
        grid.addWidget(b2, i, 3)
    lay.addLayout(grid)
    stat = QLabel()
    lay.addWidget(stat)
    row = QHBoxLayout()
    clear = QPushButton("Очистить журнал")
    row.addWidget(clear)
    cut = QPushButton("Оборвать связь")
    cut.setCheckable(True)
    cut.toggled.connect(lambda on: (bench.set_link(not on), cut.setText("Восстановить связь" if on else "Оборвать связь")))
    row.addWidget(cut)
    row.addStretch()
    lay.addLayout(row)
    log = QPlainTextEdit()
    log.setReadOnly(True)
    log.setFont(QFont("Consolas", 9))
    log.setMaximumBlockCount(20000)
    lay.addWidget(log, 1)
    clear.clicked.connect(log.clear)
    win.setCentralWidget(host)
    br.line.connect(log.appendPlainText)
    bench.log = br.line.emit

    def refresh():
        bench.emu.tick()
        for a, n in bench.emu.nozzles.items():
            hose = f" рукав {n.hose}" if getattr(n, "hose", 0) else ""
            labels[a].setText(f"состояние {n.state}  кран {'СНЯТ' + hose if n.nozzle_up else 'повешен'}  "
                              f"цена {n.price}  доза {n.dose}  налито {n.dispensed}  суммарник {n.total_l}")
        stat.setText(f"Пакетов принято верных: {bench.stats['ok']}   с ошибкой: {bench.stats['bad']}"
                     + ("" if bench.link else "   СВЯЗЬ ОБОРВАНА"))
        bench.save_state()

    t = QTimer()
    t.timeout.connect(refresh)
    t.start(300)
    threading.Thread(target=lambda: _safe_run(bench), daemon=True).start()
    win.show()
    app.exec()
    bench.stop()


def _safe_run(bench: Bench) -> None:
    try:
        bench.run()
    except Exception as e:  # noqa: BLE001
        bench.log(f"ОШИБКА: {e}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="emulator_server")
    p.add_argument("--protocol", choices=["topaz20", "iskra", "pde", "livny", "ccnet"], required=True)
    p.add_argument("--listen", required=True, help="COM11 или tcp://0.0.0.0:4001")
    p.add_argument("--addrs", default="1,2", help="адреса рукавов через запятую")
    p.add_argument("--flow", default="1.5", help="скорость налива, л/с")
    p.add_argument("--baud", type=int, help="переопределить скорость порта")
    p.add_argument("--nogui", action="store_true")
    p.add_argument("--logfile", help="дублировать журнал обмена в файл")
    p.add_argument("--commands", help="файл команд стенду: lift N / hang N / cut / link / preset N литры; "
                                         f"ccnet: {CCNET_HELP}")
    p.add_argument("--state", help="json-файл суммарников (сохраняются между запусками стенда)")
    p.add_argument("--currency-decimals", type=int, default=2,
                   help="знаков после запятой в цене/сумме колонки: 2 (формат 2.2) или 1 (формат 3.1, цены от 100 ₽)")
    p.add_argument("--products", default="2,1",
                   help="PDE: коды топлива рукавов в колонке (P24) по порядку рукавов, напр. 2,1 или 1,2")
    p.add_argument("--amount-decimals", type=int, default=2, help="PDE: знаков после запятой в сумме")
    p.add_argument("--extended", action="store_true", help="PDE: расширенный протокол (P12=1)")
    p.add_argument("--no-echo", action="store_true", help="Ливны: не повторять запрос (по умолчанию как в токовой петле)")
    p.add_argument("--topup-after-confirm", action="store_true",
                   help="АЗТ 2.0: «U» после подтверждения «8» продолжает прошлую транзакцию (долив после подтверждения)")
    p.add_argument("--stopbits", type=int, choices=[1, 2], help="переопределить число стоп-битов")
    a = p.parse_args()
    sp = {"baudrate": a.baud} if a.baud else {}
    if a.stopbits:
        sp["stopbits"] = a.stopbits
    kw = {}
    if a.protocol == "pde":
        kw = {"products": {i + 1: int(x) for i, x in enumerate(a.products.split(","))},
              "amount_decimals": a.amount_decimals, "extended": a.extended}
    if a.protocol == "livny" and a.no_echo:
        kw["echo"] = False
    if a.protocol == "topaz20" and a.topup_after_confirm:
        kw["topup_after_confirm"] = True
    if "price_decimals" in kw:
        kw["currency_decimals"] = kw.pop("price_decimals")
    else:
        kw["currency_decimals"] = a.currency_decimals
    if a.protocol == "ccnet":
        bench = CashinBench(a.listen, serial_params=sp)
    else:
        bench = Bench(a.protocol, a.listen, [int(x) for x in a.addrs.split(",")], a.flow, serial_params=sp, **kw)
    if a.state:
        bench.load_state(a.state)
    if a.commands:
        bench.watch_commands(a.commands)
    if a.logfile:
        bench.file = open(a.logfile, "a", encoding="utf-8", buffering=1)
    if a.nogui:
        try:
            bench.run()
        except KeyboardInterrupt:
            pass
    else:
        (cashin_gui if a.protocol == "ccnet" else gui)(bench)
    return 0


if __name__ == "__main__":
    sys.exit(main())
