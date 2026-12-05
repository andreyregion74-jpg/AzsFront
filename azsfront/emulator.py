"""Имитатор ТРК для протоколов «2.0» (АЗТ) и «Искра»: разработка, автотесты и показ без железа.

Модель рукава: кран (снят/повешен), цена, доза, налив с заданной скоростью, суммарники.
Имитатор отвечает на пакеты так же, как контроллер по описанию протокола.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Callable

from .protocols import iskra as isk
from .protocols import livny as lv
from .protocols import pde
from .protocols import topaz20 as tz
from .protocols.common import ProtocolError, digits, from_digits

Q2 = Decimal("0.01")


@dataclass
class NozzleModel:
    addr: int
    fuel: str = "АИ-92"
    price: Decimal = Decimal("61.50")
    flow: Decimal = Decimal("0.8")         # л/с
    nozzle_up: bool = False
    state: str = "0"                       # код состояния в «родном» протоколе
    reason: str = "0"
    full: bool = False                     # до полного бака
    dose: Decimal = Decimal(0)             # заданная доза, л
    dispensed: Decimal = Decimal(0)
    tank_left: Decimal = Decimal("37.40")  # сколько влезет в бак клиента при «полном баке»
    total_l: Decimal = Decimal("125043.27")
    total_rub: Decimal = Decimal("6870450.15")
    transaction: int = 1000
    full_read: bool = False                # протокол 2.0: полные данные прочитаны и не менялись
    topup: bool = False
    confirmed: bool = False                # протокол 2.0: налив подтверждён «8», доза ещё в памяти
    bmu_dose: Decimal = Decimal(0)
    log: list = field(default_factory=list)


class BaseEmulator:
    def __init__(self, addrs: list[int], clock: Callable[[], float] = time.monotonic, **kw):
        self.clock = clock
        self.lock = threading.RLock()
        self.nozzles = {a: NozzleModel(a, **kw) for a in addrs}
        self.t_last = clock()

    # ---------- «физика» ----------

    def tick(self) -> None:
        with self.lock:
            now = self.clock()
            dt = Decimal(str(max(0.0, now - self.t_last)))
            self.t_last = now
            for n in self.nozzles.values():
                if self.is_fueling(n):
                    limit = n.tank_left if n.full else n.dose
                    step = (n.flow * dt).quantize(Q2, ROUND_DOWN)
                    new = min(n.dispensed + step, limit)
                    add = new - n.dispensed
                    if add > 0:
                        n.dispensed = new
                        n.total_l += add
                        n.total_rub = (n.total_rub + add * n.price).quantize(Q2, ROUND_HALF_UP)
                        n.full_read = False
                    if n.dispensed >= limit:
                        self.on_dose_done(n)

    def lift(self, addr: int) -> None:
        with self.lock:
            self.tick()
            n = self.nozzles[addr]
            n.nozzle_up = True
            self.on_lift(n)

    def hang(self, addr: int) -> None:
        with self.lock:
            self.tick()
            n = self.nozzles[addr]
            n.nozzle_up = False
            self.on_hang(n)

    def bmu_preset(self, addr: int, liters: Decimal) -> None:
        with self.lock:
            n = self.nozzles[addr]
            n.bmu_dose = Decimal(liters)
            self.on_bmu(n)

    def amount(self, n: NozzleModel) -> Decimal:
        return (n.dispensed * n.price).quantize(Q2, ROUND_HALF_UP)

    # переопределяются в протокольных имитаторах
    def is_fueling(self, n: NozzleModel) -> bool: ...
    def on_dose_done(self, n: NozzleModel) -> None: ...
    def on_lift(self, n: NozzleModel) -> None: ...
    def on_hang(self, n: NozzleModel) -> None: ...
    def on_bmu(self, n: NozzleModel) -> None: ...
    def handle(self, frame: bytes) -> bytes: ...


class Topaz20Emulator(BaseEmulator):
    """Состояния: '0' кран повешен, '1' снят, '2' санкционировано, '3' налив, '4'+причина — окончен, '8' доза с БМУ."""

    def __init__(self, addrs: list[int], currency_decimals: int = 2, topup_after_confirm: bool = False, **kw):
        super().__init__(addrs, **kw)
        self.cur = currency_decimals
        # как колонки, где «U» после «8» продолжает прошлую транзакцию
        self.topup_after_confirm = topup_after_confirm

    def is_fueling(self, n):
        return n.state == "3"

    def on_dose_done(self, n):
        n.state, n.reason = "4", "0"

    def on_lift(self, n):
        if n.state == "0":
            n.state = "1"
        elif n.state == "2":
            n.state = "3"

    def on_hang(self, n):
        if n.state == "1":
            n.state = "0"
        elif n.state == "3":
            n.state, n.reason = "4", "0"

    def on_bmu(self, n):
        if n.state in ("0", "1"):
            n.state, n.dose = "8", n.bmu_dose

    def idle(self, n):
        return "1" if n.nozzle_up else "0"

    def handle(self, frame: bytes) -> bytes:
        with self.lock:
            self.tick()
            try:
                addr, cmd, data = tz.decode_request(frame)
            except (ProtocolError, IndexError):
                return b""                      # на битые пакеты ТРК не отвечает
            if addr is None:
                return b""                      # широковещательные — без ответа
            n = self.nozzles.get(addr)
            if n is None:
                return b""
            n.log.append(cmd)
            ack, can = tz.encode_response(short=tz.ACK), tz.encode_response(short=tz.CAN)
            d = data.decode("ascii")
            st = n.state
            if cmd == "1":
                return tz.encode_response(f"{st}{n.reason if st == '4' else '0'}0".encode())
            if cmd == "2":
                if st in ("0", "1", "8") or (st == "4" and n.topup):
                    if not n.topup:
                        n.dispensed = Decimal(0)
                        n.transaction += 1
                    n.topup, n.confirmed, n.state, n.full_read = False, False, "2", False
                    return ack
                return can
            if cmd == "3":
                if st in ("2", "3"):
                    n.state, n.reason = "4", "0"
                    return ack
                if st == "8":
                    n.state = self.idle(n)
                    return ack
                return can
            if cmd == "4":
                return tz.encode_response(("0" + digits(n.dispensed, 5, 2)).encode())
            if cmd == "5":
                n.full_read = True
                return tz.encode_response((digits(n.dispensed, 5, 2) + digits(self.amount(n), 7, self.cur) +
                                           digits(n.price, 4, self.cur)).encode())
            if cmd == "6":
                if d[:1] in ("1", "2") and len(d) >= 9:
                    if d[0] == "1":
                        n.total_l = from_digits(d[1:9], 2)
                    else:
                        n.total_rub = from_digits(d[1:9], 2)
                    return ack
                return tz.encode_response((digits(n.total_l, 10, 2) + digits(n.total_rub, 10, self.cur)).encode())
            if cmd == "7":
                return tz.encode_response(b"H")
            if cmd == "8":
                if st == "4" and n.full_read:
                    n.state, n.full_read, n.confirmed = self.idle(n), False, True
                    return ack
                return can
            if cmd == "P":
                return tz.encode_response(b"00000227")
            if cmd == "Q":
                if st in ("0", "1", "8"):
                    n.price = from_digits(d[:4], self.cur)
                    n.transaction += 1
                    n.topup = n.confirmed = False          # новый заказ: долива прошлого уже не будет
                    return ack
                return can
            if cmd == "S":
                if st in ("0", "1"):
                    money = from_digits(d[:6], self.cur)
                    n.dose = (money / n.price).quantize(Q2, ROUND_DOWN) if n.price else Decimal(0)
                    n.full = False
                    return ack
                return can
            if cmd == "T":
                if st in ("0", "1"):
                    n.dose = from_digits(d[:5], 2)
                    n.full = d[5:6] == "1"
                    return ack
                return can
            if cmd == "U":
                short = n.dispensed < (n.tank_left if n.full else n.dose)
                if short and (st == "4" or (st in ("0", "1") and n.confirmed and self.topup_after_confirm)):
                    n.topup = True
                    return ack
                return can
            if cmd == "V":
                if st == "2":
                    n.state = "3"
                    return ack
                return can
            if cmd == "X":
                if st in ("0", "1", "8") and n.dose:
                    return tz.encode_response(("0" + digits(n.dose, 5, 2)).encode())
                return can
            if cmd == "Y":
                return tz.encode_response(str(n.transaction).zfill(8).encode())
            if cmd == "\\":
                return can                       # внутренних ошибок нет
            return tz.encode_response(short=tz.NAK)


class IskraEmulator(BaseEmulator):
    """Состояния C2: '5' сброс, '1' готовность, '3' пуск, '4' останов, '7' останов полного бака, '8'/'9' доза с БМУ."""

    def __init__(self, addrs: list[int], volume_mode: str = "remaining", **kw):
        super().__init__(addrs, **kw)
        self.volume_mode = volume_mode
        for n in self.nozzles.values():
            n.state = "5"

    def is_fueling(self, n):
        return n.state == "3"

    def on_dose_done(self, n):
        n.state = "7" if n.full else "5"

    def on_lift(self, n):
        if n.state == "1":
            n.state = "3"

    def on_hang(self, n):
        if n.state == "3":
            n.state = "7" if n.full else "4"

    def on_bmu(self, n):
        if n.state == "5":
            n.state, n.dose, n.full = "8", n.bmu_dose, False
            n.dispensed = Decimal(0)

    def reported_volume(self, n) -> Decimal:
        if n.full or self.volume_mode == "dispensed":
            return n.dispensed
        if n.state == "5":
            return Decimal(0)
        return n.dose - n.dispensed

    def reply(self, f: isk.Frame, n: NozzleModel, error: str = "00", volume: Decimal | None = None,
              price: Decimal | None = None) -> bytes:
        c1 = (1 if (n.nozzle_up or n.state == "3") else 0)
        c2 = "6" if error != "00" else n.state
        v = self.reported_volume(n) if volume is None else volume
        return isk.Frame(f.trk, f.cmd, digits(n.price if price is None else price, 6, 2), digits(v, 6, 3),
                         error, f"{c1:X}{c2}").encode()

    # Параметры КУ «Топаз» (расширение Топаз-сервис): код -> значение. При подключении обычно читают 18, 12, 9.
    # Смысл кодов — в отдельном документе Топаз-сервиса (у нас его нет); значения подобраны как «по умолчанию».
    params: dict[int, int] = {9: 0, 12: 5, 13: 0, 18: 0}
    password = 1234

    def param(self, f) -> bytes:
        """Команды A (чтение / пароль 500), B (запись), C (информация о параметре)."""
        code = int(f.price or "0")
        if f.cmd == "A" and code == 500:                 # пароль для записи
            self._pass_ok = int(f.volume or "0") == self.password
            return isk.Frame(f.trk, f.cmd, f.price, f.volume, "00" if self._pass_ok else "14", "00").encode()
        if code not in self.params:
            return isk.Frame(f.trk, f.cmd, f.price, "000000", "10", "00").encode()
        if f.cmd == "B":
            if not getattr(self, "_pass_ok", False):
                return isk.Frame(f.trk, f.cmd, f.price, "000000", "14", "00").encode()
            self.params[code] = int(f.volume or "0")
        if f.cmd == "C":
            return isk.Frame(f.trk, f.cmd, "060300", "000000", "00", "00").encode()
        return isk.Frame(f.trk, f.cmd, f.price, f"{self.params[code]:06d}", "00", "00").encode()

    def handle(self, frame: bytes) -> bytes:
        with self.lock:
            self.tick()
            try:
                f = isk.Frame.decode(frame)
            except ProtocolError:
                return b""
            if f.cmd in ("A", "B", "C") and (f.trk == 0 or f.trk not in self.nozzles):
                return self.param(f)
            n = self.nozzles.get(f.trk)
            if n is None:
                return b""
            n.log.append(f.cmd)
            st = n.state
            if f.cmd in ("A", "B", "C"):
                return self.param(f)
            if f.cmd in ("4", "T", "U"):
                return self.reply(f, n)
            if f.cmd in ("1", "D", "9"):
                if st not in ("5", "8", "9"):
                    return self.reply(f, n, "02")
                n.price = from_digits(f.price, 2)
                if f.cmd == "1":
                    n.dose, n.full = from_digits(f.volume, 3), False
                elif f.cmd == "D":
                    money = from_digits(f.volume, 2)
                    n.dose, n.full = (money / n.price).quantize(Decimal("0.001"), ROUND_DOWN), False
                else:
                    n.full = True
                    n.dose = from_digits(f.volume, 3) or Decimal("999")
                n.dispensed, n.state = Decimal(0), "1"
                n.transaction += 1                # доза на снятый кран: налив по команде «Пуск» или после перевеса крана
                return self.reply(f, n, volume=n.dose if not n.full else Decimal(0))
            if f.cmd == "5":
                if st in ("4", "7"):                   # долив: при снятом кране налив продолжается сразу
                    n.state = "3" if n.nozzle_up else "1"
                    return self.reply(f, n)
                if st in ("8", "9"):
                    n.state = "1"
                    return self.reply(f, n)
                if st == "1" and n.nozzle_up:
                    n.state = "3"
                    return self.reply(f, n)
                return self.reply(f, n, "02")
            if f.cmd == "6":
                if st == "3":
                    n.state = "7" if n.full else "4"
                    return self.reply(f, n)
                return self.reply(f, n, "02")
            if f.cmd == "7":
                n.state = "5"
                return self.reply(f, n)
            if f.cmd == "3" and f.code == "18":
                hexval = f"{int(n.total_l * 100):08X}"
                return isk.Frame(f.trk, f.cmd, "E000" + hexval[:2], hexval[2:], "00", f"0{n.state}").encode()
            if f.cmd == "E":
                return isk.Frame(f.trk, f.cmd, digits((n.dose * n.price).quantize(Q2), 6, 2), digits(n.dose, 6, 3),
                                 "00", f"0{n.state}").encode()
            return self.reply(f, n, "02")


class LivnyEmulator(BaseEmulator):
    """Контроллер КУП-1…14 «Ливенка»: ведомый, ответ на каждый запрос.

    Последовательность: 's' → 'd'/'e' (доза) → 'u' (пуск) → при снятом кране через ~2,5 с насос включается, колонка сама
    выключается на дозе. Допущения, не подтверждённые журналом: 'd' без 'u' налив не начинает; бит 0x80 висит
    `flag80_timeout` секунд после налива."""

    def __init__(self, addrs: list[int], echo: bool = True, start_delay: float = 2.5, flag80_timeout: float = 90.0,
                 **kw):
        super().__init__(addrs, **kw)
        self.echo = echo                      # токовая петля: передатчик слышит сам себя
        self.start_delay = start_delay
        self.flag80_timeout = flag80_timeout
        self.ctl = {a: dict(dose_set=False, enabled=False, pump=False, stopped=False, start_at=None, flag80_until=0.0,
                            ram={}, eeprom={}) for a in addrs}

    def is_fueling(self, n):
        return self.ctl[n.addr]["pump"]

    def _sync(self, n) -> None:
        """Код состояния рукава для тестера и журнала: 0 свободен, 1 доза задана (ждёт «пуск»), 2 доза разрешена,
        3 налив, 4 остановлен."""
        c = self.ctl[n.addr]
        n.state = "3" if c["pump"] else "4" if c["stopped"] else "2" if c["enabled"] else "1" if c["dose_set"] else "0"

    def _flag(self, c) -> None:
        c["flag80_until"] = self.clock() + self.flag80_timeout

    def _schedule(self, n) -> None:
        c = self.ctl[n.addr]
        if c["enabled"] and not c["pump"] and not c["stopped"] and n.nozzle_up and c["start_at"] is None:
            c["start_at"] = self.clock() + self.start_delay

    def tick(self) -> None:
        with self.lock:
            now = self.clock()
            for n in self.nozzles.values():
                c = self.ctl[n.addr]
                if c["start_at"] is not None and now >= c["start_at"]:
                    c["start_at"] = None
                    if c["enabled"] and n.nozzle_up and not c["stopped"]:
                        c["pump"] = True
                        self.t_last = now       # налив считается с момента пуска насоса
            super().tick()
            for n in self.nozzles.values():
                self._sync(n)

    def on_dose_done(self, n):
        c = self.ctl[n.addr]
        c.update(pump=False, enabled=False, stopped=False, dose_set=False)
        self._flag(c)
        self._sync(n)

    def on_lift(self, n):
        self._schedule(n)
        self._sync(n)

    def on_hang(self, n):
        c = self.ctl[n.addr]
        c["start_at"] = None
        if c["pump"]:
            c.update(pump=False, stopped=True)
            self._flag(c)
        self._sync(n)

    def state_byte(self, n) -> int:
        c = self.ctl[n.addr]
        st = lv.ST_NOZZLE_UP if n.nozzle_up else 0
        busy = c["enabled"] or c["pump"] or c["stopped"]
        if c["pump"]:
            st |= lv.ST_PUMP_ON
        if c["stopped"]:
            st |= lv.ST_STOPPED
        elif c["enabled"]:
            st |= lv.ST_ENABLED
        if not (c["pump"] or c["stopped"] or c["enabled"]):
            st |= lv.ST_PUMP_OFF
        if busy or self.clock() < c["flag80_until"]:
            st |= lv.ST_FLAG80
        return st

    def answer(self, f: "lv.Request", n, data: str) -> bytes:
        return lv.Answer(f.addr, f.cmd, self.state_byte(n), data).encode()

    def handle(self, frame: bytes) -> bytes:
        with self.lock:
            try:
                return self._handle(frame)
            finally:
                for n in self.nozzles.values():
                    self._sync(n)

    def _handle(self, frame: bytes) -> bytes:
        with self.lock:
            self.tick()
            try:
                f = lv.Request.decode(frame)
            except ProtocolError:
                return b""
            n = self.nozzles.get(f.addr)
            if n is None:
                return b""
            n.log.append(f.cmd)
            c = self.ctl[f.addr]
            echo = frame if self.echo else b""
            if f.cmd in lv.READ_LEN:
                data = {"C": lambda: digits(n.price, 4, 2), "D": lambda: digits(n.dispensed, 6, 2),
                        "Q": lambda: digits(n.dose, 6, 2), "S": lambda: digits(n.total_l, 8, 2),
                        "U": lambda: digits(self.amount(n), 7, 2),
                        "X": lambda: f"{c['ram'].get(int(f.data, 16), 0):02X}",
                        "Y": lambda: f"{c['eeprom'].get(int(f.data, 16), 0):02X}"}[f.cmd]()
                return echo + self.answer(f, n, data)
            ok = bytes([lv.ACK])
            nak = bytes([lv.NAK])
            if f.cmd == "c":
                if c["pump"] or c["stopped"]:
                    return echo + nak
                n.price = from_digits(f.data, 2)
            elif f.cmd in ("d", "e"):
                if c["pump"] or c["stopped"]:
                    return echo + nak
                if f.cmd == "d":
                    n.dose = from_digits(f.data, 2)
                else:
                    n.dose = (from_digits(f.data, 2) / n.price).quantize(Q2, ROUND_DOWN)
                n.full = n.dose >= Decimal("999.99")
                n.dispensed = Decimal(0)
                c.update(dose_set=True, enabled=False, start_at=None)
                n.transaction += 1
            elif f.cmd == "s":
                if c["pump"]:
                    c.update(pump=False, stopped=True)
                    self._flag(c)
                else:                       # после «END OF FILLING» 's' выводит рукав из 88 в 81
                    was_stopped = c["stopped"]
                    c.update(dose_set=False, enabled=False, stopped=False, start_at=None)
                    if was_stopped:
                        self._flag(c)
            elif f.cmd == "u":
                if c["stopped"]:
                    c.update(stopped=False, enabled=True)
                    self._schedule(n)
                elif c["dose_set"] and not c["enabled"]:
                    c["enabled"] = True
                    self._flag(c)
                    self._schedule(n)
            elif f.cmd in ("x", "y"):
                (c["ram"] if f.cmd == "x" else c["eeprom"])[int(f.data[:2], 16)] = int(f.data[2:], 16)
            return echo + ok


class PdeEmulator(BaseEmulator):
    """Колонка Tatsuno PDE (стандартный протокол).

    Адрес = сторона ТРК, на стороне несколько рукавов. Статус `s11SN`: S — 0 заблокирована, 1 ожидание,
    2 кран снят, 3 доза принята (налив, пока кран снят), 4 отпуск окончен; N — снятый рукав.
    Колонка говорит только в ответ на ENQ: очередь сообщений, иначе CAN.
    `products` — код топлива каждого рукава в колонке (параметр P24): {рукав: код}. Доза `A` с последней
    цифрой, не совпадающей с кодом снятого рукава, колонку не включает (как на живой АЗС).
    """

    def __init__(self, addrs: list[int], products: dict[int, int] | None = None, price_decimals: int | dict = 2,
                 amount_decimals: int | dict = 2, extended: bool = False, **kw):
        super().__init__(addrs, **kw)
        self.products = products or {1: 2, 2: 1}
        self.extended = extended            # расширенный протокол (P12=1): цена 6 цифр, сумма и объём по 8
        self.pdec, self.adec = price_decimals, amount_decimals     # число или {ТРК: знаков}
        self.notes: list[str] = []          # расшифровка для журнала стенда
        for n in self.nozzles.values():
            n.state = "1"
            n.hose = 0                       # снятый рукав
            n.cur_hose = 1                   # рукав последней транзакции
            n.totals = {h: Decimal("100000.00") + 1000 * h for h in self.products}
            n.queue = []
            n.last_sent = b""
            n.last_d = ""
            n.transaction = 100

    # ---------- физика ----------

    def is_fueling(self, n):
        return n.state == "3" and n.nozzle_up and n.hose == n.cur_hose

    def tick(self) -> None:
        with self.lock:
            before = {a: n.dispensed for a, n in self.nozzles.items()}
            super().tick()
            for a, n in self.nozzles.items():
                if n.dispensed != before[a]:
                    n.totals[n.cur_hose] += n.dispensed - before[a]

    def on_dose_done(self, n):
        self._finish(n)

    def _finish(self, n):
        """Конец отпуска: последний d, затем s1140 (в живом логе рукав в этом статусе всегда 0)."""
        d = self._d(n)
        if d != n.last_d:
            n.last_d = d
            self._push(n, d)
        self._set_state(n, "4")

    def lift(self, addr: int, hose: int = 1) -> None:
        with self.lock:
            self.tick()
            n = self.nozzles[addr]
            if n.nozzle_up:
                return
            n.nozzle_up, n.hose = True, hose
            if n.state == "1":
                self._set_state(n, "2")
            elif n.state == "3":
                self._push(n, self._status(n))

    def hang(self, addr: int) -> None:
        with self.lock:
            self.tick()
            n = self.nozzles[addr]
            if not n.nozzle_up:
                return
            n.nozzle_up, n.hose = False, 0
            if n.state == "2":
                self._set_state(n, "1")
            elif n.state == "3":
                self._finish(n)

    def bmu_preset(self, addr: int, liters: Decimal) -> None:
        self.notes.append("у PDE нет дозы с пульта колонки")

    # ---------- обмен ----------

    def _push(self, n, text: str) -> None:
        n.queue.append(text)

    def _status(self, n) -> str:
        return f"s11{n.state}{n.hose if n.nozzle_up and n.state != '4' else 0}"

    def _set_state(self, n, st: str) -> None:
        n.state = st
        self._push(n, self._status(n))

    def _dec(self, v, trk: int) -> int:
        return v.get(trk, 2) if isinstance(v, dict) else v

    def _d(self, n) -> str:
        pdec, adec = self._dec(self.pdec, n.addr), self._dec(self.adec, n.addr)
        w_sum, w_vol, w_price = (8, 8, 6) if self.extended else (6, 6, 4)   # расширенный d — предположение
        return (f"d{n.transaction % 1000:03d}{n.cur_hose}" + self._fit(self.amount(n), w_sum, adec, "сумма")
                + self._fit(n.dispensed, w_vol, 2, "объём") + self._fit(n.price, w_price, pdec, "цена"))

    def _fit(self, value, count: int, dec: int, what: str) -> str:
        """Как табло колонки: не влезло — старшие разряды теряются (и пишем об этом в журнал)."""
        try:
            return digits(value, count, dec)
        except ValueError:
            s = digits(value, count + 4, dec)[-count:]
            note = f"{what} {value} не помещается в {count} цифр с {dec} знаками — уходит {s}"
            if note not in self.notes[-5:]:
                self.notes.append(note)
            return s

    def amount(self, n) -> Decimal:
        q = Decimal(1).scaleb(-self._dec(self.adec, n.addr))
        return (n.dispensed * n.price).quantize(q, ROUND_HALF_UP)

    def handle(self, frame: bytes) -> bytes:
        with self.lock:
            self.tick()
            try:
                f = pde.decode(frame)
            except ProtocolError:
                return b""
            n = self.nozzles.get(f.trk)
            if n is None:
                return b""
            if f.ctrl == pde.ENQ:
                if not n.queue and self.is_fueling(n):
                    d = self._d(n)
                    if d != n.last_d:
                        n.last_d = d
                        n.queue.append(d)
                if not n.queue:
                    return pde.encode_ctrl(f.trk, pde.CAN)
                n.last_sent = pde.encode(f.trk, n.queue.pop(0))
                return n.last_sent
            if f.ctrl == pde.NAK:
                return n.last_sent or pde.encode_ctrl(f.trk, pde.CAN)
            if f.ctrl is not None:          # ACK и прочее — без ответа
                return b""
            self.command(f.trk, n, f.text)
            return pde.encode_ctrl(f.trk, pde.ACK)

    def command(self, trk: int, n, t: str) -> None:
        n.log.append(t)
        c = t[:1]
        if c == "S":
            self._push(n, self._status(n))
            self._push(n, "e00")
        elif c == "D":
            self._push(n, self._d(n))
        elif c == "X":
            hose = int(t[1]) if len(t) > 1 and t[1].isdigit() else 1
            total = n.totals.get(hose, Decimal(0))
            self._push(n, f"x{t[1:3]}" + digits(total, 12, 2))
        elif c == "C":
            if t == "C0":
                self._set_state(n, "0")
            elif t == "C1":
                self._set_state(n, "2" if n.nozzle_up else "1")
            elif n.state in ("3", "4"):    # C2/C5/C6 — закрытие транзакции
                if n.state == "3":
                    n.dose = n.dispensed
                self._set_state(n, "2" if n.nozzle_up else "1")
            else:
                self._push(n, self._status(n))
        elif c == "A":
            self.preset(trk, n, t)
        else:
            self.notes.append(f"ТРК{trk}: неизвестная команда {t!r}")

    def preset(self, trk: int, n, t: str) -> None:
        body = t[1:]
        pdec = self._dec(self.pdec, trk)
        want = 17 if self.extended else 13
        if len(body) != want or not body.isdigit():
            self.notes.append(f"ТРК{trk}: A длины {len(body)} (ждали {want}{', расширенный протокол' if self.extended else ''}): "
                              f"{t!r} — дозу не принял")
            return
        if self.extended:
            # пример: A 0 00100000 0 001801 1 — тип, объём 8 (/100), цифра X (всегда 0?), цена 6, код
            kind, vol, price, code = body[0], from_digits(body[1:9], 2), from_digits(body[10:16], pdec), int(body[16])
            if body[9] != "0":
                self.notes.append(f"ТРК{trk}: A: 10-я цифра = {body[9]} (раньше всегда 0)")
        else:
            kind, vol, price, code = body[0], from_digits(body[1:7], 2), from_digits(body[7:12], pdec), int(body[12])
        by_code = [h for h, p in self.products.items() if p == code]
        how = (f"код {code} = продукт рукава {by_code[0]}" if by_code else f"кода {code} нет среди продуктов колонки")
        self.notes.append(f"ТРК{trk}: A тип={kind} доза={vol} л цена={price} (знаков {pdec}) "
                          f"последняя цифра {code}: {how}")
        if n.state not in ("1", "2"):
            self.notes.append(f"ТРК{trk}:   доза отклонена: состояние {n.state}")
            return
        hose = n.hose if n.nozzle_up else (by_code[0] if by_code else 0)
        if not hose or self.products.get(hose) != code:
            self.notes.append(f"ТРК{trk}:   колонка НЕ включится: у рукава {hose or '-'} код "
                              f"{self.products.get(hose, '-')}, прислан {code}")
            return
        n.cur_hose, n.price, n.dose, n.full = hose, price, vol, False
        n.dispensed = Decimal(0)
        n.transaction += 1
        n.last_d = ""
        self._set_state(n, "3")
        self._push(n, self._d(n))


class _PdeHoseView:
    """Рукав имитатора PDE для программы: адрес рукава = сторона × 10 + рукав."""

    def __init__(self, side: NozzleModel, hose: int, fuel: str = ""):
        self._side, self.hose, self.fuel = side, hose, fuel

    @property
    def nozzle_up(self) -> bool:
        return self._side.nozzle_up and self._side.hose == self.hose

    @property
    def price(self) -> Decimal:
        return self._side.price

    @price.setter
    def price(self, value) -> None:          # цена уходит в колонку с дозой; имитатор берёт её из A
        pass

    def __getattr__(self, name):
        return getattr(self._side, name)


class PdeLineEmulator:
    """Линия PDE для Station: рукава по адресам 11, 12, 21 … поверх имитатора сторон PdeEmulator."""

    def __init__(self, addrs: list[int], clock: Callable[[], float] = time.monotonic, codes: dict | None = None,
                 **kw):
        hoses = sorted({a % 10 for a in addrs})
        products = {h: h for h in hoses}
        for a, c in (codes or {}).items():   # pde_fuel_codes: в имитаторе код топлива рукава (P24)
            products[int(a) % 10] = int(c)
        self.emu = PdeEmulator(sorted({a // 10 for a in addrs}), products=products, clock=clock, **kw)
        self.nozzles = {a: _PdeHoseView(self.emu.nozzles[a // 10], a % 10) for a in addrs}
        self.lock = self.emu.lock

    def handle(self, frame: bytes) -> bytes:
        return self.emu.handle(frame)

    def tick(self) -> None:
        self.emu.tick()

    def lift(self, addr: int) -> None:
        self.emu.lift(addr // 10, addr % 10)

    def hang(self, addr: int) -> None:
        if self.nozzles[addr].nozzle_up:
            self.emu.hang(addr // 10)

    def bmu_preset(self, addr: int, liters: Decimal) -> None:
        self.emu.bmu_preset(addr // 10, liters)


def make_emulator(protocol: str, addrs: list[int], **kw) -> BaseEmulator:
    if protocol == "pde":
        kw.pop("volume_mode", None)
        kw["price_decimals"] = kw.pop("currency_decimals", 2)
        return PdeEmulator(addrs, **kw)
    kw.pop("products", None)
    kw.pop("amount_decimals", None)
    if protocol == "iskra":
        kw.pop("currency_decimals", None)
        return IskraEmulator(addrs, **kw)
    if protocol == "livny":
        kw.pop("currency_decimals", None)
        kw.pop("volume_mode", None)
        return LivnyEmulator(addrs, **kw)
    kw.pop("volume_mode", None)
    return Topaz20Emulator(addrs, **kw)
