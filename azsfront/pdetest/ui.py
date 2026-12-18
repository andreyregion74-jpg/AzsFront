"""Окно тестера PDE: подключение, поиск ТРК, таблица состояний, доза с подбором кода топлива, журнал обмена."""

from __future__ import annotations

import sys
import time
from collections import deque
from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ..emulator import PdeEmulator
from ..protocols import pde
from ..protocols.common import LineSettings
from ..transport import make_transport
from ..ui import theme
from .core import ADDR_MAX, ADDR_MIN, PumpView, Tester, Worker

COLUMNS = ["Адрес ТРК", "Состояние", "Рукав", "Литры", "Цена", "Сумма", "Код топлива", "Ошибка", "Протокол",
           "Последнее событие"]
FORMATS = ["7E1", "7E2", "7O1", "7N2", "8N1", "8E1"]
EMULATOR = "emulator"
EMU_CODES = {1: 7, 2: 4}            # коды топлива имитатора: не совпадают с номерами рукавов, чтобы был виден подбор


def com_ports() -> list[tuple[str, str]]:
    try:
        from serial.tools import list_ports
        return [(p.device, f"{p.device} — {p.description}") for p in sorted(list_ports.comports())]
    except Exception:  # noqa: BLE001 — нет pyserial или списка портов: порт можно вписать вручную
        return []


def hex_line(direction: str, data: bytes) -> str:
    """«-> 16 16 23 05   ТРК3 ENQ» — байты и расшифровка кадров."""
    frames, rest = pde.split(bytearray(data))
    parts = [(str(f) if f else "") + (f" [{err}]" if err else "") for _, f, err in frames]
    if rest:
        parts.append("[обрывок кадра]")
    return f"{direction} {data.hex(' ').upper()}   {' | '.join(p.strip() for p in parts)}"


class Bridge(QObject):
    """Сообщения из потока обмена в окно."""
    event = Signal(str, str)
    views = Signal(object, int, int)
    closed = Signal(str)


class PdeTestWindow(QWidget):
    def __init__(self, settings: QSettings | None = None):
        super().__init__()
        self.settings = settings
        self.worker: Worker | None = None
        self.tester: Tester | None = None
        self.emu: PdeEmulator | None = None
        self.pumps: dict[int, PumpView] = {}
        self.warned = False
        self.raw: deque = deque(maxlen=5000)        # (время, направление, байты) из потока обмена
        self.rx = bytearray()
        self.last_tx = b""
        self.tx_time = self.rx_time = 0.0
        self.history: deque = deque(maxlen=20000)   # весь обмен без пустых опросов — всегда попадает в файл журнала
        self.setWindowTitle("Тестер колонок PDE")
        self.resize(1180, 800)

        root = QVBoxLayout(self)
        root.addWidget(self._connection_box())
        root.addWidget(self._scan_box())
        split = QSplitter(Qt.Vertical)
        split.addWidget(self._table())
        split.addWidget(self._log_box())
        split.setSizes([280, 220])
        middle = QHBoxLayout()
        middle.addWidget(split, 1)
        middle.addWidget(self._dose_box())
        root.addLayout(middle, 1)

        self.timer = QTimer(self, interval=200)
        self.timer.timeout.connect(self._flush_raw)
        self._load()
        self._refresh_enabled()

    # ---------- разметка ----------

    def _connection_box(self) -> QWidget:
        box = QGroupBox("Линия")
        row = QHBoxLayout(box)
        self.port = QComboBox(editable=True)
        self.port.setMinimumWidth(300)
        self.port.setToolTip("COM-порт, tcp://адрес:порт для преобразователя Ethernet или имитатор")
        self.baud = QComboBox()
        self.baud.addItems(["2400", "4800", "9600", "19200"])
        self.baud.setCurrentText("9600")
        self.fmt = QComboBox()
        self.fmt.addItems(FORMATS)
        self.fmt.setCurrentText("7E2")
        self.fmt.setToolTip("Бит данных, чётность, стоповых бит. Обычно у PDE 7E")
        self.timeout = QSpinBox(minimum=50, maximum=2000, singleStep=50, value=200, suffix=" мс")
        self.timeout.setToolTip("Сколько ждать ответа колонки. Через преобразователь Ethernet — больше")
        self.btn_ports = QPushButton("Обновить")
        self.btn_ports.setToolTip("Перечитать список COM-портов")
        self.btn_ports.clicked.connect(self.refresh_ports)
        self.btn_connect = QPushButton("Подключить")
        self.btn_connect.clicked.connect(self.toggle_connection)
        for label, w in (("Порт", self.port), ("", self.btn_ports), ("Скорость", self.baud), ("Формат", self.fmt),
                         ("Ожидание", self.timeout)):
            if label:
                row.addWidget(QLabel(label))
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.btn_connect)
        self.refresh_ports()
        return box

    def _scan_box(self) -> QWidget:
        box = QGroupBox("Поиск ТРК")
        row = QHBoxLayout(box)
        self.first = QSpinBox(minimum=ADDR_MIN, maximum=ADDR_MAX, value=ADDR_MIN)
        self.last = QSpinBox(minimum=ADDR_MIN, maximum=ADDR_MAX, value=ADDR_MAX)
        self.btn_scan = QPushButton("Найти ТРК")
        self.btn_scan.clicked.connect(self.toggle_scan)
        self.progress = QProgressBar(textVisible=True)
        self.progress.setFormat("%v из %m")
        self.progress.setValue(0)
        self.btn_stop_all = QPushButton("СТОП ВСЕ")
        self.btn_stop_all.setStyleSheet("QPushButton{background:#c62828;color:white;font-weight:bold;padding:8px 24px}"
                                        "QPushButton:disabled{background:#b9a5a5;color:#eeeeee}")
        self.btn_stop_all.setToolTip("Остановить все найденные ТРК командой блокировки (C0)")
        self.btn_stop_all.clicked.connect(self.stop_all)
        self.btn_control = QPushButton("Взять все на управление")
        self.btn_control.setToolTip("Команда C1 всем найденным ТРК: разблокировать и получить состояние. "
                                    "Незакрытые отпуски и активные дозы не затрагиваются")
        self.btn_control.clicked.connect(
            lambda: self.worker and self.worker.post(self.tester.control_all))
        for w in (QLabel("Адреса с"), self.first, QLabel("по"), self.last, self.btn_scan, self.btn_control):
            row.addWidget(w)
        row.addWidget(self.progress, 1)
        row.addWidget(self.btn_stop_all)
        return box

    def _table(self) -> QWidget:
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        # явные цвета: иначе в неактивном окне текст выделенной строки белый на белом
        self.table.setStyleSheet("QTableWidget::item:selected{background:#cfe2f8;color:#12202e}")
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeToContents)
        head.setSectionResizeMode(len(COLUMNS) - 1, QHeaderView.Interactive)
        head.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._refresh_enabled)
        return self.table

    def _dose_box(self) -> QWidget:
        box = QGroupBox("Пробный налив")
        box.setFixedWidth(370)
        grid = QGridLayout(box)
        self.target = QLabel("ТРК не выбрана")
        self.target.setWordWrap(True)
        self.liters = QDoubleSpinBox(minimum=0.01, maximum=999.0, decimals=2, value=2.0, suffix=" л")
        self.price = QDoubleSpinBox(minimum=0.01, maximum=9999.0, decimals=2, value=50.0)
        self.price_dec = QComboBox()
        self.price_dec.addItem("2 знака (до 99.99)", 2)
        self.price_dec.addItem("1 знак (до 999.9)", 1)
        self.price_dec.setToolTip("Как цена настроена в колонке. В расширенном протоколе цена на два разряда длиннее")
        self.proto = QComboBox()
        self.proto.addItem("авто (по ответам)", None)
        self.proto.addItem("стандартный (P12=0)", False)
        self.proto.addItem("расширенный (P12=1)", True)
        self.code = QComboBox()
        self.code.addItem("авто", None)
        for c in (*range(1, 10), 0):
            self.code.addItem(str(c), c)
        self.code.setToolTip("Параметр P24 колонки. Авто — найденный раньше, иначе начать с номера рукава")
        self.search = QCheckBox("Подбирать код, если не запустилась")
        self.search.setChecked(True)
        for i, (text, w) in enumerate((("Доза", self.liters), ("Цена", self.price), ("Знаков цены", self.price_dec),
                                       ("Протокол", self.proto), ("Код топлива", self.code)), 1):
            grid.addWidget(QLabel(text), i, 0)
            grid.addWidget(w, i, 1)
        grid.addWidget(self.target, 0, 0, 1, 2)
        grid.addWidget(self.search, 6, 0, 1, 2)
        self.btn_start = QPushButton("Задать дозу")
        self.btn_start.clicked.connect(self.start_dose)
        self.btn_stop = QPushButton("Стоп")
        self.btn_stop.clicked.connect(self.stop_pump)
        self.btn_unblock = QPushButton("Взять на\nуправление")
        self.btn_unblock.setToolTip("Команда C1: разблокировать колонку; после неё колонка сообщает своё состояние")
        self.btn_unblock.clicked.connect(lambda: self._pump_command(lambda p: p.unblock()))
        self.btn_close = QPushButton("Закрыть отпуск")
        self.btn_close.setToolTip("Закрыть отпуск, который остался на колонке от другой программы")
        self.btn_close.clicked.connect(self.close_fill)
        self.btn_totals = QPushButton("Суммарники")
        self.btn_totals.clicked.connect(lambda: self._pump_command(lambda p: p.read_totals(range(1, 7))))
        self.totals = QLabel("")
        self.totals.setWordWrap(True)
        grid.addWidget(self.btn_start, 7, 0, 1, 2)
        grid.addWidget(self.btn_stop, 8, 0, 1, 2)
        grid.addWidget(self.btn_unblock, 9, 0)
        grid.addWidget(self.btn_close, 9, 1)
        grid.addWidget(self.btn_totals, 10, 0, 1, 2)
        grid.addWidget(self.totals, 11, 0, 1, 2)
        self.emu_box = QGroupBox("Кран имитатора")
        row = QHBoxLayout(self.emu_box)
        for text, hose in (("Снять 1", 1), ("Снять 2", 2), ("Повесить", 0)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, h=hose: self.emu_nozzle(h))
            row.addWidget(b)
        self.emu_box.hide()
        grid.addWidget(self.emu_box, 12, 0, 1, 2)
        grid.setRowStretch(13, 1)
        return box

    def _log_box(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.show_raw = QCheckBox("Показывать обмен")
        self.hide_empty = QCheckBox("без пустых опросов")
        self.hide_empty.setChecked(True)
        save, clear = QPushButton("Сохранить журнал…"), QPushButton("Очистить")
        save.clicked.connect(self.save_log)
        for w in (QLabel("Журнал"), self.show_raw, self.hide_empty):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(save)
        row.addWidget(clear)
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=20000)
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log.setFont(theme.mono_font(10))
        clear.clicked.connect(self.log.clear)
        lay.addLayout(row)
        lay.addWidget(self.log)
        return box

    # ---------- подключение ----------

    def refresh_ports(self) -> None:
        now = self.port_value() if self.port.count() else ""
        self.port.clear()
        for dev, title in com_ports():
            self.port.addItem(title, dev)
        self.port.addItem("Имитатор (без колонок)", EMULATOR)
        if now:
            self._set_port(now)

    def _set_port(self, value: str) -> None:
        i = self.port.findData(value)
        if i >= 0:
            self.port.setCurrentIndex(i)
        elif value.lower().startswith("tcp://"):
            self.port.setEditText(value)

    def port_value(self) -> str:
        i = self.port.findText(self.port.currentText())
        return self.port.itemData(i) if i >= 0 else self.port.currentText().strip()

    def line_settings(self) -> LineSettings:
        f = self.fmt.currentText()
        return LineSettings(protocol="pde", port=self.port_value(), baudrate=int(self.baud.currentText()),
                            bytesize=int(f[0]), parity=f[1], stopbits=int(f[2]),
                            timeout=self.timeout.value() / 1000, retries=3)

    def toggle_connection(self) -> None:
        if self.worker:
            self.disconnect_line()
        else:
            self.connect_line()

    def connect_line(self) -> None:
        s = self.line_settings()
        self.emu = PdeEmulator([2, 5, 11], products=dict(EMU_CODES), flow=Decimal("0.4")) if s.port == EMULATOR else None
        try:
            transport = make_transport(s, self.emu.handle if self.emu else None)
        except ValueError:
            QMessageBox.warning(self, self.windowTitle(), "Адрес преобразователя — в виде tcp://192.168.0.10:4001")
            return
        self.pumps, self.warned = {}, False
        self.raw.clear()
        self.rx.clear()
        bridge = Bridge(self)
        bridge.event.connect(self.add_event)
        bridge.views.connect(self.show_views)
        bridge.closed.connect(self._closed)
        self.tester = Tester(transport, s)
        self.tester.on_event = bridge.event.emit
        self.tester.t.log = lambda d, b: self.raw.append((time.time(), d, bytes(b)))
        self.worker = Worker(self.tester, bridge.views.emit, bridge.closed.emit)
        self.worker.start()
        self.timer.start()
        self.add_event("info", f"подключение: {s.port}" + ("" if self.emu or s.port.startswith("tcp")
                                                           else f", {s.baudrate} {self.fmt.currentText()}"))
        self._save()
        self._refresh_enabled()

    def disconnect_line(self) -> None:
        if self.worker:
            self.btn_connect.setEnabled(False)
            self.worker.quit()              # поток сам остановит колонки, закроет порт и пришлёт closed

    def _closed(self, why: str) -> None:
        self._flush_raw()
        self.timer.stop()
        self.worker = self.tester = None
        self.pumps = {}
        self.table.setRowCount(0)
        self.add_event("error" if why else "info", why or "отключено")
        self.emu = None
        self._refresh_enabled()

    def closeEvent(self, e) -> None:  # noqa: N802 — имя Qt
        if self.worker:
            if any(v.busy for v in self.pumps.values()) and QMessageBox.question(
                    self, self.windowTitle(), "Идёт налив или подбор кода. Остановить колонки и выйти?"
                    ) != QMessageBox.Yes:
                e.ignore()
                return
            self.worker.quit()
            self.worker.join(15)
        self._save()
        super().closeEvent(e)

    # ---------- команды ----------

    def selected(self) -> int | None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 and self.table.selectedItems() else None
        return int(item.text()) if item else None

    def _pump_command(self, fn, urgent: bool = False) -> None:
        addr, t, w = self.selected(), self.tester, self.worker
        if addr is None or not w:
            return

        def run():
            if addr in t.pumps:
                fn(t.pumps[addr])
        w.post(run, urgent)

    def toggle_scan(self) -> None:
        t = self.tester
        if not self.worker:
            return
        if t.scanning:
            self.worker.post(t.stop_scan)
            return
        a, b = sorted((self.first.value(), self.last.value()))
        self.worker.post(lambda: t.start_scan(a, b))

    def confirm_dose(self) -> bool:
        """Один раз за подключение: налив настоящий."""
        if self.emu or self.warned:
            return True
        m = QMessageBox(QMessageBox.Warning, "Колонка отпустит топливо",
                        "После снятия крана насос включится и топливо пойдёт по-настоящему.\n\n"
                        "Кран — в мерник или бак, рядом с колонкой — человек. При подборе кода насос включится сразу, "
                        "как только код подойдёт, даже если это случилось через полминуты.", parent=self)
        yes = m.addButton("Продолжить", QMessageBox.AcceptRole)
        m.addButton("Отмена", QMessageBox.RejectRole)
        m.exec()
        self.warned = m.clickedButton() is yes
        return self.warned

    def start_dose(self) -> None:
        if self.selected() is None or not self.confirm_dose():
            return
        kw = dict(liters=Decimal(self.liters.text().split()[0].replace(",", ".")),
                  price=Decimal(str(round(self.price.value(), 2))), code=self.code.currentData(),
                  search=self.search.isChecked(), price_decimals=self.price_dec.currentData(),
                  extended=self.proto.currentData())
        self._pump_command(lambda p: p.start(**kw))

    def stop_pump(self) -> None:
        self._pump_command(lambda p: p.stop(), urgent=True)

    def stop_all(self) -> None:
        if self.worker:
            self.worker.post(self.tester.stop_all, urgent=True)

    def close_fill(self) -> None:
        addr = self.selected()
        if addr is None:
            return
        if not self.emu and QMessageBox.question(
                self, self.windowTitle(), f"Закрыть отпуск на ТРК {addr}? Если его ведёт другая программа, "
                                          "она может не успеть прочитать итог.") != QMessageBox.Yes:
            return
        self._pump_command(lambda p: p.close_fill())

    def emu_nozzle(self, hose: int) -> None:
        addr = self.selected()
        if self.emu and addr in self.emu.nozzles:
            self.emu.hang(addr)
            if hose:
                self.emu.lift(addr, hose)

    # ---------- показ ----------

    def show_views(self, views: list[PumpView], done: int, total: int) -> None:
        if not self.worker:
            return
        keep = self.selected()
        self.progress.setMaximum(max(total, 1))
        self.progress.setValue(done)
        self.btn_scan.setText("Прервать поиск" if done < total else "Найти ТРК")
        self.pumps = {v.addr: v for v in views}
        if self.table.rowCount() != len(views):
            self.table.setRowCount(len(views))
        for r, v in enumerate(views):
            filled = v.volume or v.status in ("3", "4")
            cells = [str(v.addr), v.state, str(v.hose) if v.hose else "—",
                     f"{v.volume:.2f}" if filled else "—", f"{v.price:.2f}" if v.price else "—",
                     f"{v.amount:.2f}" if filled else "—",
                     ", ".join(f"рукав {h}: {c}" for h, c in sorted(v.codes.items())) or "—", v.error or "—",
                     "—" if v.extended is None else "расширенный" if v.extended else "стандартный", v.message]
            color = ("#c62828" if not v.online or v.status == "0" else
                     "#1b7f3b" if v.status == "3" else "#b26a00" if v.status in ("2", "4") or v.busy else "")
            for c, text in enumerate(cells):
                item = self.table.item(r, c)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(r, c, item)
                if item.text() != text:
                    item.setText(text)
                    item.setToolTip(text)
                if c == 1:
                    item.setForeground(QColor(color) if color else self.table.palette().text())
                elif c == 7:
                    item.setForeground(QColor("#c62828") if v.error else self.table.palette().text())
        if views and (keep is None or keep not in self.pumps):
            self.table.selectRow(0)
        elif keep is not None and self.selected() != keep:
            self.table.selectRow(list(self.pumps).index(keep))
        self._refresh_enabled()

    def _refresh_enabled(self) -> None:
        on = self.worker is not None
        v = self.pumps.get(self.selected() or 0) if on else None
        scanning = on and self.tester.scanning
        for w in (self.port, self.baud, self.fmt, self.timeout, self.btn_ports):
            w.setEnabled(not on)
        self.btn_connect.setText("Отключить" if on else "Подключить")
        self.btn_connect.setEnabled(not on or not self.worker._quit.is_set())
        self.btn_scan.setEnabled(on and (scanning or not any(p.busy for p in self.pumps.values())))
        self.btn_control.setEnabled(on and bool(self.pumps) and not scanning)
        self.btn_stop_all.setEnabled(on and bool(self.pumps))
        ready = v is not None and v.online and not scanning
        self.btn_start.setEnabled(ready and not v.busy)
        self.btn_stop.setEnabled(v is not None)
        self.btn_unblock.setEnabled(ready and not v.busy and v.status in ("", "0"))
        self.btn_close.setEnabled(ready and not v.busy and v.status in ("4", "0"))
        self.btn_totals.setEnabled(ready)
        self.emu_box.setVisible(self.emu is not None)
        self.emu_box.setEnabled(v is not None)
        self.target.setText(f"<b>ТРК {v.addr}</b> — {v.state}" if v else "ТРК не выбрана")
        self.totals.setText("<br>".join(f"Рукав {h}: {t:.2f} л" for h, t in sorted(v.totals.items())) if v else "")

    def add_event(self, kind: str, text: str) -> None:
        self._flush_raw()
        mark = {"error": "!", "result": "*"}.get(kind, " ")
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')} {mark} {text}")

    def _flush_raw(self) -> None:
        """Обмен из потока: байты ответа склеиваются до следующей отправки, пустые опросы скрываются."""
        lines = []
        while self.raw:
            ts, d, data = self.raw.popleft()
            if d == "<-":
                self.rx += data
                self.rx_time = ts
                continue
            self._exchange(lines)
            self.last_tx, self.tx_time = data, ts
        if self.show_raw.isChecked() and lines:
            self.log.appendPlainText("\n".join(lines))

    def _exchange(self, lines: list[str]) -> None:
        tx, rx = self.last_tx, bytes(self.rx)
        self.last_tx = b""
        self.rx.clear()
        if not tx:
            return
        empty = tx[-1] == pde.ENQ and len(tx) == 4 and (not rx or rx[-4:] == tx[:3] + bytes([pde.CAN]))
        if empty and self.hide_empty.isChecked() and rx:
            return
        sent, got = (time.strftime("%H:%M:%S", time.localtime(ts)) + f".{int(ts * 1000) % 1000:03d}"
                     for ts in (self.tx_time, self.rx_time))
        new = [f"{sent}   {hex_line('->', tx)}",
               f"{got}   {hex_line('<-', rx)}" if rx else f"{sent}   <- нет ответа"]
        if tx[-1] == pde.ACK and len(tx) == 4 and not rx:
            new.pop()                       # на подтверждение ответа и не бывает
        lines += new
        if not empty or not rx:
            self.history += new

    def save_log(self) -> None:
        name, _ = QFileDialog.getSaveFileName(self, "Сохранить журнал", time.strftime("pde_%Y-%m-%d_%H-%M.txt"),
                                              "Текст (*.txt)")
        if name:
            self._flush_raw()
            text = "\n".join([self.log.toPlainText(), "", "===== ОБМЕН С КОЛОНКАМИ =====", *self.history, ""])
            try:
                Path(name).write_text(text, encoding="utf-8")
            except OSError as e:
                QMessageBox.warning(self, self.windowTitle(), f"Не удалось записать файл: {e}")

    # ---------- настройки ----------

    def _load(self) -> None:
        if self.settings:
            self._set_port(str(self.settings.value("port", "")))
            self.baud.setCurrentText(str(self.settings.value("baud", "9600")))
            self.fmt.setCurrentText(str(self.settings.value("format", "7E2")))
            self.timeout.setValue(int(self.settings.value("timeout", 200)))

    def _save(self) -> None:
        if self.settings:
            for k, v in (("port", self.port_value()), ("baud", self.baud.currentText()),
                         ("format", self.fmt.currentText()), ("timeout", self.timeout.value())):
                self.settings.setValue(k, v)


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    theme.apply_theme(app)
    icon = Path(theme.__file__).with_name("azsfront.ico")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    win = PdeTestWindow(QSettings("AzsFront", "PdeTest"))
    win.show()
    return app.exec()
