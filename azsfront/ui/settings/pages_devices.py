"""Страница «Устройства» окна «Параметры системы»: линии связи с ТРК и уровнемеры."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QGroupBox,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QPushButton, QSpinBox, QStackedWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ... import devstatus
from ...kassa.atol import DEFAULTS as ATOL_DEFAULTS
from ...cashin.base import DRIVER_NAMES as CASHIN_NAMES
from ...kassa.base import DRIVER_NAMES
from ...kassa.poscenter import DEFAULTS as POSCENTER_DEFAULTS
from ...stationcfg import (GAUGE_TYPES, GAUGE_UNITS, PDE_SIDE_MAX, format_codes, parse_codes, pde_addr, remap_codes, side_moves,
                           valid_side)
from .common import (DEFAULT_PORT, error_red, MONEY_ROUND, PDE_PRICE_FORMATS, PRICE_FORMATS, PROTOCOLS, TOPUP_MODES, VOLUME_MODES,
                     Page, com_ports, combo, grey_label, grey_text, bold_font)
from .pages_fuel import _int, _table
from .pages_general import _Guarded
from .pages_cashin import apply_cashin
from .pages_kassa import apply_driver

BAUDS = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
PORT_HINT = "COMn — USB–RS-485; tcp://IP:порт — Ethernet-преобразователь; emulator — имитатор"
GAUGE_PORT = dict(baudrate=9600, bytesize=8, parity="N", stopbits=1, timeout=0.5)
OWN_KEYS = ("direct_start", "topup_mode")    # ключи «Параметров протокола» Топаза; у Искры — iskra_*, у PDE — pde_*
# Искра: делитель -> знаков после запятой
ISKRA_DIVIDERS = [(3, "1000"), (2, "100"), (1, "10"), (0, "1")]
ISKRA_COUNTER_DIVIDERS = [(None, "по делителю объёма (1000 → 100)"), (3, "1000"), (2, "100"), (1, "10"), (0, "1")]


def _protocol_key(key: str) -> bool:
    return key in OWN_KEYS or key.startswith(("pde_", "iskra_"))


PDE_HINT = ("PDE: адрес ТРК — как выставлен на колонке (1, 2, 3 …), один на все пистолеты ТРК; "
            "рукав = номер пистолета")


def link_color(level: str) -> str:
    """Цвет текста связи: есть — зелёный, частично / эмулятор — тёмно-жёлтый, нет — красный, неизвестно — серый."""
    from .. import theme
    return {"ok": theme.tok("ok_green"), "warn": theme.tok("warn_text"),
            "bad": theme.tok("red_text")}.get(level, grey_text())


def free_side(entries: list[dict]) -> int:
    """PDE: наименьший адрес ТРК (сторона), не занятый на линии."""
    used = {lp.get("side") for lp in entries}
    side = 1
    while side in used:
        side += 1
    return side


def _port_box() -> QComboBox:
    box = QComboBox()
    box.setEditable(True)
    box.addItems(com_ports() + ["emulator", "tcp://192.168.1.50:4001"])
    return box


class _Link(QWidget):
    """Поля связи (порт, скорость, биты, чётность, стоп, тайм-аут) — общие для линии и уровнемера."""

    def __init__(self):
        super().__init__()
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        self.port = _port_box()
        form.addRow("Порт", self.port)
        hint = QLabel(f"<small>{PORT_HINT}</small>")
        hint.setStyleSheet(f"color: {grey_text()};")
        form.addRow(hint)
        self.baud = combo([(b, str(b)) for b in BAUDS], 4800)
        form.addRow("Скорость, бит/с", self.baud)
        self.bits = combo([(7, "7"), (8, "8")], 7)
        form.addRow("Биты данных", self.bits)
        self.parity = combo([("N", "Нет"), ("E", "Чёт"), ("O", "Нечёт"), ("S", "Пробел (space)"), ("M", "Маркер (mark)")], "E")
        form.addRow("Чётность", self.parity)
        self.stop = combo([(1, "1"), (2, "2")], 2)
        form.addRow("Стоповые биты", self.stop)
        self.timeout = QSpinBox()
        self.timeout.setRange(50, 5000)
        self.timeout.setSuffix(" мс")
        form.addRow("Тайм-аут ответа", self.timeout)
        self.form = form

    def show_values(self, d: dict) -> None:
        self.port.setEditText(str(d.get("port", "")))
        for w, key, default in ((self.baud, "baudrate", 4800), (self.bits, "bytesize", 7),
                                (self.parity, "parity", "E"), (self.stop, "stopbits", 2)):
            w.setCurrentIndex(max(w.findData(d.get(key, default)), 0))
        self.timeout.setValue(int(round(float(d.get("timeout", 0.4)) * 1000)))

    def wire(self, write, write_text, finish) -> None:
        """`write(key, value)` — записать значение в рабочую копию; `write_text` — то же при наборе текста
        (поле не перерисовывается); `finish` — после набора, значение уже без пробелов по краям."""
        self.port.editTextChanged.connect(lambda t: write_text("port", t))
        self.port.lineEdit().editingFinished.connect(lambda: finish("port", self.port.currentText()))
        for w, key in ((self.baud, "baudrate"), (self.bits, "bytesize"), (self.parity, "parity"),
                       (self.stop, "stopbits")):
            w.currentIndexChanged.connect(lambda _i, w=w, key=key: write(key, w.currentData()))
        self.timeout.valueChanged.connect(lambda v: write("timeout", v / 1000))


class ProtocolDialog(QDialog):
    """«Параметры протокола…»: у каждого протокола — свои поля, чужие скрыты (и недоступны).
    АЗТ 2.0 — формат цены, «V», долив; Искра — данные отпуска, флаг потери связи, делители;
    PDE — цена, расширенный протокол, рубли → литры, коды топлива P24."""

    def __init__(self, parent, line: dict):
        super().__init__(parent)
        self.line = line
        proto = line.get("protocol", "topaz20")
        self.setWindowTitle(f"Параметры протокола — {dict(PROTOCOLS).get(proto, proto)}")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.form = form
        rows: dict[str, list] = {"topaz20": [], "iskra": [], "pde": []}

        def add(owner: str, label, widget=None):
            if widget is None:
                form.addRow(label)
                rows[owner].append(label)
            else:
                form.addRow(label, widget)
                rows[owner].append(widget)

        # АЗТ 2.0
        self.price_fmt = combo(PRICE_FORMATS, int(line.get("currency_decimals", 2)))
        add("topaz20", "Формат цены колонки", self.price_fmt)
        self.direct_start = QCheckBox("Безусловный пуск («V»), если кран снят до оплаты")
        self.direct_start.setChecked(bool(line.get("direct_start", True)))
        add("topaz20", self.direct_start)
        self.topup_mode = combo(TOPUP_MODES, line.get("topup_mode", "before_confirm"))
        add("topaz20", "Долив", self.topup_mode)
        # Искра
        self.vol_mode = combo(VOLUME_MODES, line.get("iskra_volume_mode", "auto"))
        add("iskra", "Данные отпуска", self.vol_mode)
        self.link_flag = QCheckBox("Определять отсутствие связи с ТРК по флагу потери связи")
        self.link_flag.setChecked(bool(line.get("iskra_link_flag", True)))
        add("iskra", self.link_flag)
        self.div_volume = combo(ISKRA_DIVIDERS, int(line.get("iskra_volume_decimals", 3)))
        add("iskra", "Делитель объёма", self.div_volume)
        self.div_price = combo(ISKRA_DIVIDERS, int(line.get("iskra_price_decimals", 2)))
        add("iskra", "Делитель цены", self.div_price)
        self.div_money = combo(ISKRA_DIVIDERS, int(line.get("iskra_money_decimals", 2)))
        add("iskra", "Делитель стоимости", self.div_money)
        self.div_counter = combo(ISKRA_COUNTER_DIVIDERS, line.get("iskra_counter_decimals"))
        add("iskra", "Делитель объёма счётчиков ТРК", self.div_counter)
        self.iskra_hint = QLabel("<small>Делитель 1000 — 3 знака после запятой, 100 — 2, "
                                 "10 — 1. Должны совпадать с настройкой контроллера.</small>")
        add("iskra", self.iskra_hint)
        # PDE
        self.pde_price = combo(PDE_PRICE_FORMATS, int(line.get("currency_decimals", 2)))
        add("pde", "Цена", self.pde_price)
        self.pde_ext = QCheckBox("Расширенный протокол колонки (P12 = 1)")
        self.pde_ext.setChecked(bool(line.get("pde_extended", False)))
        add("pde", self.pde_ext)
        self.pde_round = combo(MONEY_ROUND, line.get("pde_money_round", "down"))
        add("pde", "Рубли → литры", self.pde_round)
        self.pde_codes = QLineEdit(format_codes(line.get("pde_fuel_codes", {})))
        self.pde_codes.setPlaceholderText("пусто — код = номер рукава; напр. 11=2, 12=1")
        add("pde", "Коды топлива в колонке, P24", self.pde_codes)
        self.pde_hint = QLabel("<small>PDE: адрес ТРК — как на колонке, рукав = номер пистолета. Коды P24 — "
                               "по «адрес ТРК × 10 + рукав»: ТРК 2 пист. 1 → 21</small>")
        add("pde", self.pde_hint)
        for owner, widgets in rows.items():
            for w in widgets:
                w.setEnabled(owner == proto)
                form.setRowVisible(w, owner == proto)
        lay.addLayout(form)
        if proto not in rows:
            lay.addWidget(grey_label("У этого протокола своих параметров нет."))
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {error_red()};")
        self.error_label.setFont(bold_font())
        self.error_label.hide()
        lay.addWidget(self.error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("ОК")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def problem(self) -> str:
        """Ошибка в полях (окно не закрывается по «ОК»), пусто — всё верно."""
        if self.line.get("protocol", "topaz20") == "pde":
            try:
                parse_codes(self.pde_codes.text(), self.line.get("name", ""))
            except ValueError as e:
                return str(e)
        return ""

    def accept(self) -> None:
        text = self.problem()
        if text:
            self.error_label.setText(text)
            self.error_label.show()
            self.pde_codes.setFocus()
            return
        super().accept()

    def apply(self) -> None:
        proto = self.line.get("protocol", "topaz20")
        if proto == "topaz20":
            self.line["currency_decimals"] = self.price_fmt.currentData()
            self.line["direct_start"] = self.direct_start.isChecked()
            self.line["topup_mode"] = self.topup_mode.currentData()
        elif proto == "pde":
            codes = parse_codes(self.pde_codes.text(), self.line.get("name", ""))
            self.line["currency_decimals"] = self.pde_price.currentData()
            self.line["pde_extended"] = self.pde_ext.isChecked()
            self.line["pde_money_round"] = self.pde_round.currentData()
            self.line["pde_fuel_codes"] = codes
        elif proto == "iskra":
            self.line["iskra_volume_mode"] = self.vol_mode.currentData()
            self.line["iskra_link_flag"] = self.link_flag.isChecked()
            self.line["iskra_volume_decimals"] = self.div_volume.currentData()
            self.line["iskra_price_decimals"] = self.div_price.currentData()
            self.line["iskra_money_decimals"] = self.div_money.currentData()
            if self.div_counter.currentData() is None:
                self.line.pop("iskra_counter_decimals", None)
            else:
                self.line["iskra_counter_decimals"] = self.div_counter.currentData()


class LinePage(QWidget):
    """Одна линия связи: параметры, ТРК на линии, адреса пистолетов."""

    C_PUMP, C_NOZZLE, C_FUEL, C_ADDR = range(4)
    changed = None          # назначается DevicesPage: вызывается после правки рабочей копии
    text_changed = None     # то же при наборе текста: страницу не перечитывать
    error = None            # назначается DevicesPage: показать ошибку (text, field)

    def __init__(self):
        super().__init__()
        self.cfg: dict = {}
        self.index = -1
        self._loading = False
        self.pump_boxes: dict[int, QCheckBox] = {}
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        lay.addLayout(left, 1)

        g = QGroupBox("Линия связи")
        f = QFormLayout(g)
        self.name = QLineEdit()
        f.addRow("Название", self.name)
        self.protocol = combo(PROTOCOLS, "topaz20")
        f.addRow("Протокол", self.protocol)
        self.link = _Link()
        self.port, self.baud, self.bits = self.link.port, self.link.baud, self.link.bits
        self.parity, self.stop, self.timeout = self.link.parity, self.link.stop, self.link.timeout
        f.addRow(self.link)
        self.retries = QSpinBox()
        self.retries.setRange(1, 10)
        f.addRow("Попыток приёма-передачи", self.retries)
        self.link_label = QLabel("")
        self.link_label.setWordWrap(True)
        self.link_label.setFont(bold_font())
        f.addRow("Связь", self.link_label)
        left.addWidget(g)
        self.protocol_button = QPushButton("Параметры протокола…")
        left.addWidget(self.protocol_button)
        left.addStretch(1)

        right = QVBoxLayout()
        lay.addLayout(right, 1)
        self.pumps_group = QGroupBox("ТРК на этой линии")
        self.pumps_grid = QGridLayout(self.pumps_group)
        right.addWidget(self.pumps_group)
        self.table = _table(["ТРК", "Пист.", "Марка", "Адрес"])
        right.addWidget(self.table, 1)
        self.pde_hint = grey_label(PDE_HINT)
        self.pde_hint.setWordWrap(True)
        right.addWidget(self.pde_hint)
        row = QHBoxLayout()
        self.auto_button = QPushButton("Расставить адреса по порядку")
        row.addWidget(self.auto_button)
        row.addStretch(1)
        right.addLayout(row)

        self.name.textChanged.connect(lambda t: self._write_text("name", t))
        self.name.editingFinished.connect(lambda: self._finish("name", self.name.text()))
        self.protocol.currentIndexChanged.connect(self._protocol_changed)
        self.link.wire(self._write, self._write_text, self._finish)
        self.retries.valueChanged.connect(lambda v: self._write("retries", v))
        self.table.itemChanged.connect(self._address_edited)
        self.auto_button.clicked.connect(self.auto_addresses)
        self.protocol_button.clicked.connect(self.open_protocol_dialog)

    def show_link(self, link) -> None:
        if link is None or not link.text:
            self.link_label.setText("")
            return
        self.link_label.setText(link.text)
        self.link_label.setStyleSheet(f"color: {link_color(link.level)};")

    # --- данные ---------------------------------------------------------------------------------
    @property
    def line(self) -> dict | None:
        lines = self.cfg.get("lines") or []
        return lines[self.index] if 0 <= self.index < len(lines) else None

    def _pumps(self) -> list[dict]:
        return self.cfg.get("pumps") or []

    def _pump(self, no) -> dict | None:
        return next((p for p in self._pumps() if p.get("number") == no), None)

    def _write(self, key: str, value) -> None:
        line = self.line
        if self._loading or line is None:
            return
        line[key] = value
        if self.changed:
            self.changed()

    def _write_text(self, key: str, value: str) -> None:
        """Набор текста: в рабочую копию как есть, страницу не перечитываем (курсор и пробелы целы)."""
        obj = self.line
        if self._loading or obj is None:
            return
        obj[key] = value
        if self.text_changed:
            self.text_changed()

    def _finish(self, key: str, value: str) -> None:
        obj = self.line
        if self._loading or obj is None:
            return
        obj[key] = value.strip()
        if self.text_changed:
            self.text_changed()

    def load(self, cfg: dict, index: int) -> None:
        self.cfg, self.index = cfg, index
        line = self.line
        if line is None:
            return
        self._loading = True
        try:
            self.name.setText(line.get("name", ""))
            self.protocol.setCurrentIndex(max(self.protocol.findData(line.get("protocol", "topaz20")), 0))
            self.link.show_values(line)
            self.retries.setValue(int(line.get("retries", 3)))
            self._fill_pumps()
            self._fill_table()
        finally:
            self._loading = False

    def _fill_pumps(self) -> None:
        while self.pumps_grid.count():
            w = self.pumps_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.pump_boxes = {}
        own = {lp.get("pump") for lp in self.line.get("pumps") or []}
        elsewhere: dict = {}
        for i, other in enumerate(self.cfg.get("lines") or []):
            if i != self.index:
                for lp in other.get("pumps") or []:
                    elsewhere.setdefault(lp.get("pump"), other.get("name") or f"Линия {i + 1}")
        for k, p in enumerate(self._pumps()):
            no = p.get("number")
            box = QCheckBox(f"ТРК {no}")
            if no in elsewhere and no not in own:
                box.setText(f"ТРК {no} (на {elsewhere[no]})")
                box.setEnabled(False)
            box.setChecked(no in own)
            box.toggled.connect(lambda on, no=no: self._toggle_pump(no, on))
            self.pump_boxes[no] = box
            self.pumps_grid.addWidget(box, k // 4, k % 4)

    def _fuel_of(self, nozzle: dict) -> str:
        tank = next((t for t in self.cfg.get("tanks") or [] if t.get("number") == nozzle.get("tank")), None)
        return str(tank.get("fuel", "")) if tank else ""

    def _pde(self) -> bool:
        return (self.line or {}).get("protocol") == "pde"

    def _fill_table(self) -> None:
        """Пистолеты ТРК линии. PDE — в столбце адрес ТРК (один на все пистолеты ТРК, правка — для всей ТРК)."""
        pde = self._pde()
        self.table.setHorizontalHeaderItem(self.C_ADDR, QTableWidgetItem("Адрес ТРК" if pde else "Адрес"))
        self.pde_hint.setVisible(pde)
        self.auto_button.setText("Расставить адреса ТРК по порядку" if pde else "Расставить адреса по порядку")
        self.table.setRowCount(0)
        r = 0
        for lp in sorted(self.line.get("pumps") or [], key=lambda x: x.get("pump", 0)):
            pump = self._pump(lp.get("pump"))
            for n in sorted((pump.get("nozzles") or []) if pump else [], key=lambda x: x.get("number", 0)):
                self.table.insertRow(r)
                if pde:
                    addr = str(lp.get("side", ""))
                else:
                    addr = str((lp.get("addresses") or {}).get(str(n.get("number")), ""))
                cells = [str(lp.get("pump")), str(n.get("number")), self._fuel_of(n), addr]
                for c, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
                    if c == self.C_ADDR:
                        flags |= Qt.ItemIsEditable
                        item.setData(Qt.UserRole, (lp.get("pump"), str(n.get("number"))))
                        if pde and valid_side(lp.get("side")):
                            item.setToolTip(f"Рукав {n.get('number')}; адрес обмена с колонкой "
                                            f"{pde_addr(lp['side'], n.get('number') or 0)}")
                    item.setFlags(flags)
                    self.table.setItem(r, c, item)
                r += 1

    # --- правки ---------------------------------------------------------------------------------
    def _toggle_pump(self, no, on: bool) -> None:
        if self._loading or self.line is None:
            return
        entries = self.line.setdefault("pumps", [])
        if on and not any(lp.get("pump") == no for lp in entries):
            pump = self._pump(no)
            nozzles = (pump.get("nozzles") or []) if pump else []
            if self._pde():                                 # следующий свободный адрес ТРК
                entries.append({"pump": no, "side": free_side(entries)})
            else:
                used = {a for lp in entries for a in (lp.get("addresses") or {}).values()}
                addresses = {}
                addr = 1
                for n in nozzles:
                    while addr in used:
                        addr += 1
                    addresses[str(n.get("number"))] = addr
                    used.add(addr)
                entries.append({"pump": no, "addresses": addresses})
        elif not on:
            self.line["pumps"] = [lp for lp in entries if lp.get("pump") != no]
        self._loading = True
        try:
            self._fill_table()
        finally:
            self._loading = False
        if self.changed:
            self.changed()

    def _address_edited(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != self.C_ADDR or self.line is None:
            return
        pump_no, nozzle = item.data(Qt.UserRole)
        entry = next(lp for lp in self.line["pumps"] if lp.get("pump") == pump_no)
        value = _int(item.text())
        if self._pde():
            self._side_edited(entry, value)
            return
        problem = None
        if value is None or value <= 0:
            problem = "Адрес — целое число больше нуля"
        elif any(a == value and (lp is not entry or k != nozzle)
                 for lp in self.line["pumps"] for k, a in (lp.get("addresses") or {}).items()):
            problem = f"Адрес {value} уже занят на линии «{self.line.get('name', '')}»"
        if problem:
            self._loading = True
            try:
                item.setText(str(entry["addresses"].get(nozzle, "")))
            finally:
                self._loading = False
            if self.error:
                self.error(problem, "addr")
            return
        entry.setdefault("addresses", {})[nozzle] = value
        item.setText(str(value))
        if self.changed:
            self.changed()

    def _refill(self) -> None:
        self._loading = True
        try:
            self._fill_table()
        finally:
            self._loading = False

    def _side_edited(self, entry: dict, value) -> None:
        """PDE: адрес ТРК правится у любого пистолета и меняется для всей ТРК."""
        problem = None
        if value is None or not valid_side(value):
            problem = f"Адрес ТРК — целое число от 1 до {PDE_SIDE_MAX}, как выставлен на колонке (P21)"
        elif any(lp is not entry and lp.get("side") == value for lp in self.line["pumps"]):
            problem = f"Адрес ТРК {value} уже занят на линии «{self.line.get('name', '')}»"
        if problem:
            self._refill()
            if self.error:
                self.error(problem, "addr")
            return
        remap_codes(self.line, side_moves(self.cfg, {entry.get("pump"): entry.get("side")},
                                          {entry.get("pump"): value}))       # коды P24 — за адресом
        entry["side"] = value
        self._refill()
        if self.changed:
            self.changed()

    def auto_addresses(self) -> None:
        line = self.line
        if line is None:
            return
        addr = 1
        before = {lp.get("pump"): lp.get("side") for lp in line.get("pumps") or []}
        for side, lp in enumerate(sorted(line.get("pumps") or [], key=lambda x: x.get("pump", 0)), start=1):
            pump = self._pump(lp.get("pump"))
            nozzles = sorted((pump.get("nozzles") or []) if pump else [], key=lambda x: x.get("number", 0))
            if line.get("protocol") == "pde":         # подсказка 1, 2, 3 … — адрес вводится как на колонке
                lp.pop("addresses", None)
                lp["side"] = side
                continue
            addresses = {}
            for n in nozzles:
                addresses[str(n.get("number"))] = addr
                addr += 1
            lp["addresses"] = addresses
        if line.get("protocol") == "pde":
            remap_codes(line, side_moves(self.cfg, before, {lp.get("pump"): lp.get("side")
                                                             for lp in line.get("pumps") or []}))
        self._loading = True
        try:
            self._fill_table()
        finally:
            self._loading = False
        if self.changed:
            self.changed()

    def _protocol_changed(self, *_) -> None:
        line = self.line
        if self._loading or line is None:
            return
        proto = self.protocol.currentData()
        was_pde = line.get("protocol") == "pde"
        line["protocol"] = proto
        if was_pde != (proto == "pde"):                         # адрес ТРК (PDE) <-> адреса пистолетов
            self._convert_addresses(line)
        for key in [k for k in line if _protocol_key(k)]:       # параметры протокола прежнего — не к новому
            del line[key]
        line["currency_decimals"] = 2                           # 1 знак PDE и формат 3.1 Топаза — разное
        d = DEFAULT_PORT[proto]
        line.update(d)                                          # типовые параметры порта протокола
        self._loading = True
        try:
            self.link.show_values(line)
        finally:
            self._loading = False
        if self.changed:
            self.changed()

    def _convert_addresses(self, line: dict) -> None:
        """Смена протокола: PDE — адреса ТРК по порядку (1, 2 …), иначе — адреса пистолетов по порядку."""
        entries = sorted(line.get("pumps") or [], key=lambda x: x.get("pump", 0))
        addr = 1
        for side, lp in enumerate(entries, start=1):
            if line["protocol"] == "pde":
                lp.pop("addresses", None)
                lp["side"] = side
                continue
            lp.pop("side", None)
            pump = self._pump(lp.get("pump"))
            addresses = {}
            for n in sorted((pump.get("nozzles") or []) if pump else [], key=lambda x: x.get("number", 0)):
                addresses[str(n.get("number"))] = addr
                addr += 1
            lp["addresses"] = addresses
        self._refill()

    def open_protocol_dialog(self) -> bool:
        line = self.line
        if line is None:
            return False
        dlg = ProtocolDialog(self, line)
        if dlg.exec() != QDialog.Accepted:
            return False
        dlg.apply()
        if self.changed:
            self.changed()
        return True


class GaugePage(QWidget):
    """Один уровнемер: тип, связь, резервуары и адрес зонда каждого."""

    def __init__(self):
        super().__init__()
        self.cfg: dict = {}
        self.index = -1
        self._loading = False
        self.tank_boxes: dict[int, QCheckBox] = {}
        self.probe_spins: dict[int, QSpinBox] = {}
        self.changed = None
        self.text_changed = None
        self.error = None
        lay = QVBoxLayout(self)
        g = QGroupBox("Уровнемер")
        f = QFormLayout(g)
        self.name = QLineEdit()
        f.addRow("Название", self.name)
        self.type_box = combo(GAUGE_TYPES, "math")
        f.addRow("Тип", self.type_box)
        self.units = combo(GAUGE_UNITS, "metric")
        self.units_label = QLabel("Единицы консоли")
        f.addRow(self.units_label, self.units)
        self.poll = QSpinBox()
        self.poll.setRange(1, 3600)
        self.poll.setValue(10)
        f.addRow("Период опроса, с", self.poll)
        lay.addWidget(g)
        self.port_group = QGroupBox("Связь")
        pl = QVBoxLayout(self.port_group)
        self.link = _Link()
        self.port, self.baud, self.bits = self.link.port, self.link.baud, self.link.bits
        self.parity, self.stop, self.timeout = self.link.parity, self.link.stop, self.link.timeout
        pl.addWidget(self.link)
        lay.addWidget(self.port_group)
        self.tanks_group = QGroupBox("Резервуары на этом уровнемере · адрес зонда")
        self.tanks_grid = QGridLayout(self.tanks_group)
        lay.addWidget(self.tanks_group)
        lay.addStretch(1)

        self.name.textChanged.connect(lambda t: self._write_text("name", t))
        self.name.editingFinished.connect(lambda: self._finish("name", self.name.text()))
        self.type_box.currentIndexChanged.connect(self._type_changed)
        self.poll.valueChanged.connect(lambda v: self._write("poll_s", v))
        self.units.currentIndexChanged.connect(lambda *_: self._write("units", self.units.currentData()))
        self.link.wire(self._write, self._write_text, self._finish)

    @property
    def gauge(self) -> dict | None:
        gauges = self.cfg.get("levelgauges") or []
        return gauges[self.index] if 0 <= self.index < len(gauges) else None

    def _write(self, key: str, value) -> None:
        g = self.gauge
        if self._loading or g is None:
            return
        g[key] = value
        if self.changed:
            self.changed()

    def _write_text(self, key: str, value: str) -> None:
        """Набор текста: в рабочую копию как есть, страницу не перечитываем (курсор и пробелы целы)."""
        obj = self.gauge
        if self._loading or obj is None:
            return
        obj[key] = value
        if self.text_changed:
            self.text_changed()

    def _finish(self, key: str, value: str) -> None:
        obj = self.gauge
        if self._loading or obj is None:
            return
        obj[key] = value.strip()
        if self.text_changed:
            self.text_changed()

    def load(self, cfg: dict, index: int) -> None:
        self.cfg, self.index = cfg, index
        g = self.gauge
        if g is None:
            return
        self._loading = True
        try:
            self.name.setText(g.get("name", ""))
            self.type_box.setCurrentIndex(max(self.type_box.findData(g.get("type", "math")), 0))
            self.link.show_values({**GAUGE_PORT, **g})
            try:
                self.poll.setValue(int(g.get("poll_s") or 10))
            except (TypeError, ValueError):
                self.poll.setValue(10)
            self.port_group.setVisible(g.get("type", "math") != "math")
            self.units.setCurrentIndex(max(self.units.findData(g.get("units", "metric")), 0))
            self._show_units(g.get("type", "math"))
            self._fill_tanks()
        finally:
            self._loading = False

    def _fill_tanks(self) -> None:
        while self.tanks_grid.count():
            w = self.tanks_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.tank_boxes, self.probe_spins = {}, {}
        own = {gt.get("tank"): gt for gt in self.gauge.get("tanks") or []}
        elsewhere: dict = {}
        for i, other in enumerate(self.cfg.get("levelgauges") or []):
            if i != self.index:
                for gt in other.get("tanks") or []:
                    elsewhere.setdefault(gt.get("tank"), other.get("name") or f"Уровнемер {i + 1}")
        known = {t.get("number") for t in self.cfg.get("tanks") or []}
        # резервуары из списка, затем номера, которых нет (повреждённый файл) — их можно снять
        rows = [(t.get("number"), t.get("fuel", "")) for t in self.cfg.get("tanks") or []]
        rows += [(no, "нет в списке резервуаров") for no in own if no not in known]
        for r, (no, fuel_text) in enumerate(rows):
            box = QCheckBox(f"Резервуар {no} — {fuel_text}")
            if no in elsewhere and no not in own:
                box.setText(f"{box.text()} (на {elsewhere[no]})")
                box.setEnabled(False)
            box.setChecked(no in own)
            spin = QSpinBox()
            spin.setRange(0, 255)
            spin.setValue(int(own[no].get("probe", 1)) if no in own else 1)
            spin.setEnabled(no in own)
            box.toggled.connect(lambda on, no=no: self._toggle_tank(no, on))
            spin.valueChanged.connect(lambda v, no=no: self._probe(no, v))
            self.tank_boxes[no], self.probe_spins[no] = box, spin
            self.tanks_grid.addWidget(box, r, 0)
            self.tanks_grid.addWidget(spin, r, 1)
        self.tanks_grid.setColumnStretch(0, 1)

    def _toggle_tank(self, no, on: bool) -> None:
        g = self.gauge
        if self._loading or g is None:
            return
        tanks = g.setdefault("tanks", [])
        if on and not any(gt.get("tank") == no for gt in tanks):
            used = {gt.get("probe") for gt in tanks}
            probe = 1
            while probe in used:
                probe += 1
            self._loading = True
            try:
                self.probe_spins[no].setValue(probe)
            finally:
                self._loading = False
            tanks.append({"tank": no, "probe": probe})
        elif not on:
            g["tanks"] = [gt for gt in tanks if gt.get("tank") != no]
        self.probe_spins[no].setEnabled(on)
        if self.changed:
            self.changed()

    def _probe(self, no, value: int) -> None:
        g = self.gauge
        if self._loading or g is None:
            return
        tanks = g.get("tanks") or []
        mine = next((gt for gt in tanks if gt.get("tank") == no), None)
        if mine is None:
            return
        if any(gt is not mine and gt.get("probe") == value for gt in tanks):
            self._loading = True
            try:
                self.probe_spins[no].setValue(int(mine.get("probe", 1)))
            finally:
                self._loading = False
            if self.error:
                self.error(f"Адрес зонда {value} уже занят на уровнемере «{g.get('name', '')}»", "probe")
            return
        mine["probe"] = value
        if self.changed:
            self.changed()

    def _type_changed(self, *_) -> None:
        g = self.gauge
        if self._loading or g is None:
            return
        kind = self.type_box.currentData()
        g["type"] = kind
        if kind != "math":
            for key, value in GAUGE_PORT.items():
                g.setdefault(key, value)
            g.setdefault("port", "emulator")
            self._loading = True
            try:
                self.link.show_values(g)
            finally:
                self._loading = False
        self.port_group.setVisible(kind != "math")
        self._show_units(kind)
        if self.changed:
            self.changed()

    def _show_units(self, kind: str) -> None:
        """Единицы — только у Veeder-Root: консоль отдаёт показания в своих единицах."""
        self.units.setVisible(kind == "veeder_root")
        self.units_label.setVisible(kind == "veeder_root")


class DevicesPage(_Guarded):
    """«Устройства»: обзор линий и уровнемеров; страницы линии и уровнемера открываются из дерева."""

    COLUMNS = ["Название", "Вид", "Тип / протокол", "Порт", "Связь"]
    COL_LINK = 4
    REFRESH_MS = 2000
    status_source = None    # () -> devstatus.statuses(...) работающих устройств; назначает главное меню (нет — без связи)

    def __init__(self, page_id: str = "devices", parent=None):
        super().__init__(page_id, "Устройства", parent)
        self._rows: list[tuple] = []            # что в строке обзора: ("line", i) / ("gauge", i) / ("kassa", None)
        self.timer = QTimer(self)
        self.timer.setInterval(self.REFRESH_MS)
        self.timer.timeout.connect(self.refresh_links)
        self.stack = QStackedWidget()
        self.body.addWidget(self.stack, 1)

        overview = QWidget()
        ov = QVBoxLayout(overview)
        ov.setContentsMargins(0, 0, 0, 0)
        self.table = _table(self.COLUMNS)
        ov.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_line_button = QPushButton("Добавить линию")
        self.add_gauge_button = QPushButton("Добавить уровнемер")
        self.add_kassa_button = QPushButton("Добавить кассу")
        self.add_cashin_button = QPushButton("Добавить купюроприёмник")
        self.delete_button = QPushButton("Удалить")
        for b in (self.add_line_button, self.add_gauge_button, self.add_kassa_button):
            row.addWidget(b)
        row.addStretch(1)
        ov.addLayout(row)
        row = QHBoxLayout()                     # в один ряд подписи не помещаются
        row.addWidget(self.add_cashin_button)
        row.addWidget(self.delete_button)
        row.addStretch(1)
        ov.addLayout(row)
        self.stack.addWidget(overview)
        self.line_page = LinePage()
        self.gauge_page = GaugePage()
        self.stack.addWidget(self.line_page)
        self.stack.addWidget(self.gauge_page)
        for sub in (self.line_page, self.gauge_page):
            sub.changed = self._sub_changed
            sub.text_changed = self._text_changed
            sub.error = self.show_error
        self.fields.update({"name": self.line_page.name, "port": self.line_page.port,
                            "pumps": self.line_page.pumps_group, "addr": self.line_page.table,
                            "tanks": self.gauge_page.tanks_group,
                            "probe": self.gauge_page.tanks_group})

        self.add_line_button.clicked.connect(self._add_line)
        self.add_gauge_button.clicked.connect(self._add_gauge)
        self.add_kassa_button.clicked.connect(self._add_kassa)
        self.add_cashin_button.clicked.connect(self._add_cashin)
        self.delete_button.clicked.connect(self._delete)

    # --- данные ---------------------------------------------------------------------------------
    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self._loading = True
        try:
            self._fill()
            current = self.stack.currentWidget()
            if current is self.line_page:
                if self.line_page.index < len(cfg.get("lines") or []):
                    self.line_page.load(cfg, self.line_page.index)
                else:
                    self.show_overview()
            elif current is self.gauge_page:
                if self.gauge_page.index < len(cfg.get("levelgauges") or []):
                    self.gauge_page.load(cfg, self.gauge_page.index)
                else:
                    self.show_overview()
        finally:
            self._loading = False

    def _lines(self) -> list[dict]:
        return self.cfg.setdefault("lines", [])

    def _gauges(self) -> list[dict]:
        return self.cfg.setdefault("levelgauges", [])

    def _kassa(self) -> dict | None:
        """Раздел `kassa`, если касса добавлена (выбран драйвер)."""
        k = self.cfg.get("kassa") or {}
        return k if k.get("driver") else None

    def _cashin(self) -> dict | None:
        c = self.cfg.get("cash_acceptor") or {}
        return c if c.get("driver") else None

    def tree_children(self) -> list[tuple[str, str]]:
        kids = [(f"line:{i}", ln.get("name") or f"Линия {i + 1}") for i, ln in enumerate(self.cfg.get("lines") or [])]
        kids += [(f"gauge:{i}", g.get("name") or f"Уровнемер {i + 1}")
                 for i, g in enumerate(self.cfg.get("levelgauges") or [])]
        return kids

    def select_child(self, child_id: str) -> None:
        kind, _, rest = child_id.partition(":")
        i = _int(rest)
        if i is None:
            return
        if kind == "line" and 0 <= i < len(self.cfg.get("lines") or []):
            self.line_page.load(self.cfg, i)
            self.stack.setCurrentWidget(self.line_page)
            name = self._lines()[i].get("name") or f"Линия {i + 1}"
        elif kind == "gauge" and 0 <= i < len(self.cfg.get("levelgauges") or []):
            self.gauge_page.load(self.cfg, i)
            self.stack.setCurrentWidget(self.gauge_page)
            name = self._gauges()[i].get("name") or f"Уровнемер {i + 1}"
        else:
            return
        self.title_bar.setText(f"Устройства — {name}".upper())
        self.refresh_links()

    def show_overview(self) -> None:
        self.stack.setCurrentIndex(0)
        self.title_bar.setText("УСТРОЙСТВА")

    def _fill(self) -> None:
        self.table.setRowCount(0)
        rows = [(ln.get("name", ""), "Линия ТРК", dict(PROTOCOLS).get(ln.get("protocol"), ln.get("protocol", "")),
                 ln.get("port", ""), "") for ln in self._lines()]
        self._rows = [("line", i) for i in range(len(self._lines()))]
        types = dict(GAUGE_TYPES)
        rows += [(g.get("name", ""), "Уровнемер", types.get(g.get("type"), g.get("type", "")),
                  "" if g.get("type", "math") == "math" else g.get("port", ""), "") for g in self._gauges()]
        self._rows += [("gauge", i) for i in range(len(self._gauges()))]
        kassa = self._kassa()
        if kassa:
            rows.append(("Касса", "Касса (ККМ)", DRIVER_NAMES.get(kassa["driver"], kassa["driver"]),
                         self._kassa_port(kassa), ""))
            self._rows.append(("kassa", None))
        self.add_kassa_button.setEnabled(not kassa)
        cashin = self._cashin()
        if cashin:
            rows.append(("Купюроприёмник", "Купюроприёмник", CASHIN_NAMES.get(cashin["driver"], cashin["driver"]),
                         cashin.get("port", ""), ""))
            self._rows.append(("cashin", None))
        self.add_cashin_button.setEnabled(not cashin)
        for r, cells in enumerate(rows):
            self.table.insertRow(r)
            for c, text in enumerate(cells):
                item = QTableWidgetItem(str(text))
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(r, c, item)
        self.refresh_links()

    @staticmethod
    def _kassa_port(kassa: dict) -> str:
        driver = kassa.get("driver") or ""
        part = kassa.get(driver) or {}
        if driver == "poscenter":
            part = {**POSCENTER_DEFAULTS, **part}
        elif driver == "atol":
            part = {**ATOL_DEFAULTS, **part}
        if not isinstance(part, dict) or "connection" not in part:
            return ""
        if part.get("connection") == "tcp":
            return f"{part.get('ip', '')}:{part.get('tcp_port', '')}"
        if part.get("connection") == "usb":
            return "USB"
        return f"COM{part.get('com_port', '')}"

    def links(self) -> list:
        """Связь по строкам обзора (тот же порядок, что `_rows`)."""
        try:
            found = self.status_source() if self.status_source else None
        except Exception:  # noqa: BLE001 — сбой опроса состояния не мешает настройкам
            found = None
        ports = com_ports()
        out = []
        for kind, i in self._rows:
            if found is None:
                out.append(devstatus.Link(devstatus.OFF, ""))
            elif kind == "line":
                out.append(devstatus.config_line_link(found, self._lines()[i], ports))
            elif kind == "gauge":
                g = self._gauges()[i]
                if g.get("type", "math") == "math":
                    out.append(devstatus.Link(devstatus.OK, "по наливам (без связи)"))
                else:
                    out.append(found.get(("gauge", g.get("name", "")),
                                         devstatus.Link(devstatus.OFF, "не применено — сохраните настройки")))
            else:
                out.append(found.get(kind, devstatus.Link(devstatus.OFF, "")))       # «kassa», «cashin»
        return out

    def refresh_links(self) -> None:
        """Колонка «Связь» обзора и строка состояния порта на странице линии."""
        links = self.links()
        for r, link in enumerate(links):
            item = self.table.item(r, self.COL_LINK) if r < self.table.rowCount() else None
            if item is None:
                continue
            mark = ("●" if link.level != devstatus.OFF else "○") if link.text else ""
            item.setText(f"{mark} {link.text}".strip())
            item.setForeground(QBrush(QColor(link_color(link.level))))
            item.setToolTip(link.text)
        if self.stack.currentWidget() is self.line_page:
            r = next((k for k, row in enumerate(self._rows) if row == ("line", self.line_page.index)), None)
            self.line_page.show_link(links[r] if r is not None and r < len(links) else None)

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.refresh_links()
        self.timer.start()

    def hideEvent(self, e) -> None:  # noqa: N802
        self.timer.stop()
        super().hideEvent(e)

    def _sub_changed(self) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            self._fill()
        finally:
            self._loading = False
        self.clear_error()
        self.changed.emit()
        cur = self.stack.currentWidget()
        if cur in (self.line_page, self.gauge_page):             # название в заголовке и подписи ТРК/резервуаров
            self.select_child(f"{'line' if cur is self.line_page else 'gauge'}:{cur.index}")

    def _text_changed(self) -> None:
        """Набор названия/порта: обновить обзор, дерево и заголовок, но не перечитывать панель."""
        if self._loading:
            return
        self._loading = True
        try:
            self._fill()
        finally:
            self._loading = False
        self.clear_error()
        self.changed.emit()
        cur = self.stack.currentWidget()
        if cur in (self.line_page, self.gauge_page):
            obj = cur.line if cur is self.line_page else cur.gauge
            fallback = f"{'Линия' if cur is self.line_page else 'Уровнемер'} {cur.index + 1}"
            self.title_bar.setText(f"Устройства — {obj.get('name') or fallback}".upper())

    def _structure_changed(self) -> None:
        self._loading = True
        try:
            self._fill()
        finally:
            self._loading = False
        self.clear_error()
        self.changed.emit()

    # --- добавить / удалить ---------------------------------------------------------------------
    def _add_line(self) -> None:
        port = (com_ports() or ["COM1"])[0]
        n = len(self._lines()) + 1
        self._lines().append({"name": f"Линия {n}", "protocol": "topaz20", "port": port, **DEFAULT_PORT["topaz20"],
                              "retries": 3, "pumps": []})
        self._structure_changed()

    def _add_gauge(self) -> None:
        n = len(self._gauges()) + 1
        self._gauges().append({"name": f"Уровнемер {n}", "type": "math", "tanks": []})
        self._structure_changed()

    def _add_kassa(self) -> None:
        """Список драйверов касс; выбранный драйвер и есть касса станции (одна касса, одно юрлицо)."""
        names = [name for key, name in DRIVER_NAMES.items() if key]
        name, ok = QInputDialog.getItem(self, "Добавить кассу", "Драйвер кассы", names, 0, False)
        if not ok:
            return
        driver = next(key for key, n in DRIVER_NAMES.items() if n == name)
        apply_driver(self.cfg.setdefault("kassa", {}), driver, self.cfg.get("legal_entities"))
        self._structure_changed()

    def _add_cashin(self) -> None:
        apply_cashin(self.cfg, "ccnet")                     # драйвер пока один, приёмник — тоже
        self._structure_changed()

    def _delete(self) -> None:
        r = self.table.currentRow()
        lines = self._lines()
        if r < 0:
            return
        if r < len(self._rows) and self._rows[r][0] == "cashin":
            if not self.ask_delete("купюроприёмник"):
                return
            self.cfg["cash_acceptor"]["driver"] = ""        # порт и номиналы остаются на случай возврата
        elif r < len(lines):
            if not self.ask_delete(f"линию «{lines[r].get('name') or f'Линия {r + 1}'}»"):
                return
            del lines[r]
        elif r - len(lines) < len(self._gauges()):
            k = r - len(lines)
            if not self.ask_delete(f"уровнемер «{self._gauges()[k].get('name') or f'Уровнемер {k + 1}'}»"):
                return
            del self._gauges()[k]
        elif r - len(lines) - len(self._gauges()) == 0 and self._kassa():
            if not self.ask_delete("кассу"):
                return
            self.cfg["kassa"]["driver"] = ""                # параметры драйверов остаются: вернёте кассу — они на месте
        else:
            return
        self.show_overview()
        self._structure_changed()


def create_pages() -> list[Page]:
    return [DevicesPage()]
