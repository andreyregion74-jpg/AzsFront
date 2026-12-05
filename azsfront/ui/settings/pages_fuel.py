"""Страницы окна «Параметры системы»: «Топливо» (справочник марок) и «Резервуары»."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QTableWidget, QTableWidgetItem)

from ...stationcfg import SUBJECTS, UNITS, default_subject
from .calibration import CalibrationDialog
from .common import Page, grey_label
from .pages_general import _Guarded

ENTITY_NONE = None
PRICE_LOCKED_TIP = "Цена меняется при закрытой смене (Смена → Цены ГСМ)"


def _table(columns: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels(columns)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    return table


def _buttons(page: Page) -> tuple[QPushButton, QPushButton, QHBoxLayout]:
    row = QHBoxLayout()
    add, delete = QPushButton("Добавить"), QPushButton("Удалить")
    row.addWidget(add)
    row.addWidget(delete)
    return add, delete, row


def _number(text: str):
    """Неотрицательное число из текста (запятая допустима): целое, если без дробной части; иначе None."""
    try:
        d = Decimal(text.strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d < 0:
        return None
    return int(d) if d == d.to_integral_value() else float(d)


def _whole(text) -> int | None:
    """Неотрицательное целое из текста или числа (запятая допустима, дробь округляется); иначе None."""
    try:
        d = Decimal(str(text).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d < 0:
        return None
    return int(d.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _whole_text(value) -> str:
    """Показ числа резервуара — целым (11732,000 → 11732); нечисло — как есть."""
    if value is None or value == "":
        return ""
    n = _whole(value)
    return str(value) if n is None else str(n)


def _int(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


class _TablePage(_Guarded):
    """Общее: правка ячейки с возвратом прежнего текста при ошибке, перезаполнение без `changed`."""

    def _quiet(self, action) -> None:
        self._loading = True
        try:
            action()
        finally:
            self._loading = False

    def _revert(self, item: QTableWidgetItem, text: str, problem: str, field: str = "") -> None:
        self._quiet(lambda: item.setText(text))
        self.show_error(problem, field)

    def _fill_then_changed(self) -> None:
        self._quiet(self._fill)
        self.clear_error()
        self.changed.emit()

    def _fill(self) -> None:
        raise NotImplementedError


# --- Топливо ------------------------------------------------------------------------------------------
class FuelPage(_TablePage):
    COLUMNS = ["№", "Код", "Марка", "Описание", "Ед.", "Цена, ₽", "Юрлицо", "Налоговая группа",
               "Признак предмета", "Секция"]
    COL_NO, COL_CODE, COL_NAME, COL_DESC, COL_UNIT, COL_PRICE, COL_ENTITY, COL_TAX, COL_SUBJECT, COL_SECTION = range(10)

    def __init__(self, page_id: str = "fuel", parent=None):
        super().__init__(page_id, "Топливо", parent)
        self.price_locked = False               # открытая смена: цена — только через «Смена → Цены ГСМ»
        self.locked_names: set[str] = set()     # марки, уже стоящие на ТРК; новая марка — цена вводится здесь
        self.table = _table(self.COLUMNS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        for col, width in ((self.COL_NO, 40), (self.COL_CODE, 50), (self.COL_NAME, 100), (self.COL_UNIT, 70),
                           (self.COL_PRICE, 80), (self.COL_ENTITY, 140), (self.COL_TAX, 125),
                           (self.COL_SUBJECT, 175), (self.COL_SECTION, 60)):
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(self.COL_DESC, QHeaderView.Stretch)      # описание забирает остаток ширины
        self.body.addWidget(self.table, 1)
        self.add_button, self.delete_button, row = _buttons(self)
        row.addWidget(QLabel("Марка и цена — здесь; в «ТРК» они только показываются"))
        row.addStretch(1)
        self.body.addLayout(row)
        self.fields.update({"no": self.table, "code": self.table, "name": self.table, "price": self.table,
                            "legal_entity": self.table})
        self.table.itemChanged.connect(self._item_changed)
        self.add_button.clicked.connect(self._add)
        self.delete_button.clicked.connect(self._delete)

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self._quiet(self._fill)

    def lock_price(self, locked: bool, names: set[str]) -> None:
        """Цена марок `names` (применённых, стоящих на ТРК) только для чтения (при открытой смене), с подсказкой.
        Новая марка цены на ТРК ещё не имеет — её цена вводится здесь."""
        self.price_locked, self.locked_names = locked, set(names)
        self._quiet(self._fill)

    def _fuels(self) -> list[dict]:
        return self.cfg.setdefault("fuels", [])

    def unit_box(self, row: int) -> QComboBox:
        return self.table.cellWidget(row, self.COL_UNIT)

    def subject_box(self, row: int) -> QComboBox:
        return self.table.cellWidget(row, self.COL_SUBJECT)

    def _fill(self) -> None:
        current = self.table.currentRow()
        self.table.setRowCount(0)
        entities = self.cfg.get("legal_entities") or []
        for r, f in enumerate(self._fuels()):
            self.table.insertRow(r)
            cells = {self.COL_NO: f.get("no"), self.COL_CODE: f.get("code"), self.COL_NAME: f.get("name"),
                     self.COL_DESC: f.get("description"), self.COL_PRICE: f.get("price"),
                     self.COL_TAX: f.get("tax_group"), self.COL_SECTION: f.get("section")}
            for col, value in cells.items():
                self.table.setItem(r, col, QTableWidgetItem("" if value is None else str(value)))
            if self.price_locked and f.get("name") in self.locked_names:
                price = self.table.item(r, self.COL_PRICE)
                price.setFlags(price.flags() & ~Qt.ItemIsEditable)
                price.setToolTip(PRICE_LOCKED_TIP)
            unit = QComboBox()
            unit.addItems(UNITS if f.get("unit") in UNITS else [*UNITS, str(f.get("unit"))])
            unit.setCurrentText(str(f.get("unit", "л")))
            unit.currentIndexChanged.connect(lambda _i, b=unit, k=r: self._unit_changed(k, b))
            self.table.setCellWidget(r, self.COL_UNIT, unit)
            entity = QComboBox()
            entity.addItem("", ENTITY_NONE)
            for e in entities:
                entity.addItem(f"{e.get('code')} — {e.get('name', '')}", e.get("code"))
            if f.get("legal_entity") is not None and entity.findData(f["legal_entity"]) < 0:
                entity.addItem(str(f["legal_entity"]), f["legal_entity"])      # битая ссылка видна, а не теряется
            entity.setCurrentIndex(max(entity.findData(f.get("legal_entity")), 0))
            entity.currentIndexChanged.connect(lambda _i, b=entity, k=r: self._entity_changed(k, b))
            self.table.setCellWidget(r, self.COL_ENTITY, entity)
            subject = QComboBox()
            subject.addItems(SUBJECTS if f.get("subject") in SUBJECTS else [*SUBJECTS, str(f.get("subject"))])
            subject.setCurrentText(str(f.get("subject", SUBJECTS[0])))
            subject.currentIndexChanged.connect(lambda _i, b=subject, k=r: self._subject_changed(k, b))
            self.table.setCellWidget(r, self.COL_SUBJECT, subject)
        if 0 <= current < self.table.rowCount():
            self.table.selectRow(current)

    # --- правки ---------------------------------------------------------------------------------
    def _unit_changed(self, row: int, box: QComboBox) -> None:
        if self._loading:
            return
        fuel = self._fuels()[row]
        old, new = fuel.get("unit", "л"), box.currentText()
        if fuel.get("subject") == default_subject(old):        # признак не меняли вручную — следует за единицей
            fuel["subject"] = default_subject(new)
            self._quiet(lambda: self.subject_box(row).setCurrentText(fuel["subject"]))
        fuel["unit"] = new
        self._edited()

    def _entity_changed(self, row: int, box: QComboBox) -> None:
        if self._loading:
            return
        self._fuels()[row]["legal_entity"] = box.currentData()
        self._edited()

    def _subject_changed(self, row: int, box: QComboBox) -> None:
        if self._loading:
            return
        self._fuels()[row]["subject"] = box.currentText()
        self._edited()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        r, col, text = item.row(), item.column(), item.text().strip()
        fuels = self._fuels()
        fuel = fuels[r]
        if col in (self.COL_NO, self.COL_CODE):
            key, label = ("no", "№") if col == self.COL_NO else ("code", "Код")
            value = _int(text)
            problem = None
            if value is None:
                problem = f"{label} топлива — целое число"
            elif any(f is not fuel and f.get(key) == value for f in fuels):
                problem = f"{label} топлива {value} уже есть"
            if problem:
                self._revert(item, str(fuel.get(key, "")), problem, key)
                return
            fuel[key] = value
        elif col == self.COL_NAME:
            old = fuel.get("name")
            problem = None
            if not text:
                problem = "Марка не может быть пустой"
            elif any(f is not fuel and str(f.get("name", "")).strip() == text for f in fuels):
                problem = f"Марка «{text}» уже есть"
            if problem:
                self._revert(item, str(old), problem, "name")
                return
            fuel["name"] = text
            for tank in self.cfg.get("tanks") or []:          # резервуары следуют за названием марки
                if tank.get("fuel") == old:
                    tank["fuel"] = text
        elif col == self.COL_DESC:
            fuel["description"] = item.text()
        elif col == self.COL_PRICE:
            try:
                price = Decimal(text.replace(",", "."))
                if not price.is_finite() or price <= 0:
                    raise InvalidOperation
                price = price.quantize(Decimal("0.01"))      # огромное число (1e40) не помещается — InvalidOperation
            except (InvalidOperation, ValueError):
                self._revert(item, str(fuel.get("price", "")), "Цена — число больше нуля, например 61,50", "price")
                return
            fuel["price"] = str(price)
            self._quiet(lambda: item.setText(fuel["price"]))
        else:                                                 # налоговая группа, секция — целые
            key = "tax_group" if col == self.COL_TAX else "section"
            value = _int(text)
            if value is None or value < 0:
                self._revert(item, str(fuel.get(key, "")), "Нужно целое число")
                return
            fuel[key] = value
        self._edited()

    def _add(self) -> None:
        fuels = self._fuels()
        no = max((int(f.get("no") or 0) for f in fuels), default=0) + 1
        code = no
        while any(f.get("code") == code for f in fuels):
            code += 1
        names = {str(f.get("name", "")) for f in fuels}
        n = 1
        while f"Новая марка {n}" in names:
            n += 1
        fuels.append({"no": no, "code": code, "name": f"Новая марка {n}", "description": "", "unit": "л",
                      "price": "0.00", "legal_entity": None, "tax_group": 1, "subject": default_subject("л"),
                      "section": 1})
        self._fill_then_changed()
        self.table.selectRow(len(fuels) - 1)

    def _delete(self) -> None:
        r = self.table.currentRow()
        fuels = self._fuels()
        if not 0 <= r < len(fuels):
            return
        used = [str(t.get("number")) for t in self.cfg.get("tanks") or [] if t.get("fuel") == fuels[r].get("name")]
        if used:
            word = "резервуаре" if len(used) == 1 else "резервуарах"
            self.show_error(f"Марка используется в {word} {', '.join(used)}", "name")
            return
        del fuels[r]
        self._fill_then_changed()


# --- Резервуары ---------------------------------------------------------------------------------------
class TanksPage(_TablePage):
    COLUMNS = ["№", "Марка", "Объём, л", "Высота, мм", "М. остаток, мм", "М. остаток, л", "Трубопровод, л",
               "Остаток на начало, л", "Вода, мм (порог)"]
    COL_NO, COL_FUEL, COL_CAPACITY, COL_HEIGHT, COL_DEAD_MM, COL_DEAD_L, COL_PIPE, COL_VOLUME, COL_WATER = range(9)
    NUMERIC = {COL_HEIGHT: "height_mm", COL_DEAD_MM: "dead_mm", COL_DEAD_L: "dead_l", COL_PIPE: "pipe_l",
               COL_WATER: "water_alarm_mm"}
    DEFAULTS = {"water_alarm_mm": 50}          # остальные числовые поля по умолчанию 0

    def __init__(self, page_id: str = "tanks", parent=None):
        super().__init__(page_id, "Резервуары", parent)
        self.table = _table(self.COLUMNS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_NO, QHeaderView.Fixed)
        self.table.setColumnWidth(self.COL_NO, 60)
        header.setSectionResizeMode(self.COL_VOLUME, QHeaderView.ResizeToContents)
        self.body.addWidget(self.table, 1)
        self.add_button, self.delete_button, row = _buttons(self)
        self.calibration_button = QPushButton("Градуировка")
        self.calibration_button.setEnabled(False)
        self.calibration_button.clicked.connect(self._calibrate)
        row.addWidget(self.calibration_button)
        row.addStretch(1)
        self.body.addLayout(row)
        self.body.addWidget(grey_label("Блокировки по тревогам и утечки — позже"))
        self.fields.update({"number": self.table, "fuel": self.table, "capacity": self.table})
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.add_button.clicked.connect(self._add)
        self.delete_button.clicked.connect(self._delete)

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self._quiet(self._fill)

    def _selection_changed(self) -> None:
        self.calibration_button.setEnabled(0 <= self.table.currentRow() < len(self._tanks())
                                           and bool(self.table.selectedItems()))

    def _calibrate(self) -> None:
        r = self.table.currentRow()
        tanks = self._tanks()
        if not 0 <= r < len(tanks):
            return
        dialog = CalibrationDialog(tanks[r], tanks, self)
        if dialog.exec() == CalibrationDialog.Accepted:
            tanks[r]["calibration"] = dialog.result_calibration()
            self._edited()

    def _tanks(self) -> list[dict]:
        return self.cfg.setdefault("tanks", [])

    def _fill(self) -> None:
        current = self.table.currentRow()
        self.table.setRowCount(0)
        names = [str(f.get("name", "")) for f in self.cfg.get("fuels") or []]
        for r, t in enumerate(self._tanks()):
            self.table.insertRow(r)
            volume = t.get("volume")
            cells = {self.COL_NO: t.get("number"), self.COL_CAPACITY: t.get("capacity"),
                     self.COL_HEIGHT: t.get("height_mm", 0), self.COL_DEAD_MM: t.get("dead_mm", 0),
                     self.COL_DEAD_L: t.get("dead_l", 0), self.COL_PIPE: t.get("pipe_l", 0),
                     self.COL_VOLUME: None if volume is None else volume,
                     self.COL_WATER: t.get("water_alarm_mm", self.DEFAULTS["water_alarm_mm"])}
            for col, value in cells.items():
                text = str(value) if col == self.COL_NO and value is not None else _whole_text(value)
                self.table.setItem(r, col, QTableWidgetItem(text))
            box = QComboBox()
            box.addItems(names if t.get("fuel") in names else [*names, str(t.get("fuel", ""))])
            box.setCurrentText(str(t.get("fuel", "")))
            box.currentIndexChanged.connect(lambda _i, b=box, k=r: self._fuel_changed(k, b))
            self.table.setCellWidget(r, self.COL_FUEL, box)
        if 0 <= current < self.table.rowCount():
            self.table.selectRow(current)

    def _fuel_changed(self, row: int, box: QComboBox) -> None:
        if self._loading:
            return
        self._tanks()[row]["fuel"] = box.currentText()
        self._edited()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        r, col, text = item.row(), item.column(), item.text().strip()
        tanks = self._tanks()
        tank = tanks[r]
        if col == self.COL_NO:
            value = _int(text)
            problem = None
            if value is None or value <= 0:
                problem = "№ резервуара — целое число больше нуля"
            elif any(t is not tank and t.get("number") == value for t in tanks):
                problem = f"Резервуар № {value} уже есть"
            if problem:
                self._revert(item, str(tank.get("number", "")), problem, "number")
                return
            old = tank.get("number")
            tank["number"] = value
            for pump in self.cfg.get("pumps") or []:           # пистолеты и уровнемеры следуют за номером
                for nozzle in pump.get("nozzles") or []:
                    if nozzle.get("tank") == old:
                        nozzle["tank"] = value
            for gauge in self.cfg.get("levelgauges") or []:
                for gt in gauge.get("tanks") or []:
                    if gt.get("tank") == old:
                        gt["tank"] = value
        elif col == self.COL_CAPACITY:
            value = _whole(text)
            if not value:
                self._revert(item, _whole_text(tank.get("capacity", "")), "Объём — число больше нуля", "capacity")
                return
            tank["capacity"] = value
        elif col == self.COL_VOLUME:
            if not text:
                tank["volume"] = None                          # остаток неизвестен
            else:
                value = _whole(text)
                if value is None:
                    old = tank.get("volume")
                    self._revert(item, _whole_text(old), "Остаток — число не меньше нуля")
                    return
                tank["volume"] = value
                tank["since"] = datetime.now().isoformat(timespec="seconds")
        else:
            value = _whole(text)
            if value is None:
                key = self.NUMERIC[col]
                self._revert(item, _whole_text(tank.get(key, self.DEFAULTS.get(key, 0))), "Нужно число не меньше нуля")
                return
            tank[self.NUMERIC[col]] = value
        self._edited()

    def _add(self) -> None:
        tanks = self._tanks()
        fuels = self.cfg.get("fuels") or []
        tanks.append({"number": max((int(t.get("number") or 0) for t in tanks), default=0) + 1,
                      "fuel": str(fuels[0].get("name", "")) if fuels else "", "capacity": 10000, "volume": None,
                      "height_mm": 0, "dead_mm": 0, "dead_l": 0, "pipe_l": 0})
        self._fill_then_changed()
        self.table.selectRow(len(tanks) - 1)

    def _delete(self) -> None:
        r = self.table.currentRow()
        tanks = self._tanks()
        if not 0 <= r < len(tanks):
            return
        number = tanks[r].get("number")
        for pump in self.cfg.get("pumps") or []:
            for nozzle in pump.get("nozzles") or []:
                if nozzle.get("tank") == number:
                    self.show_error(f"Резервуар подключён к ТРК {pump.get('number')}, пистолет {nozzle.get('number')}",
                                    "number")
                    return
        for i, gauge in enumerate(self.cfg.get("levelgauges") or []):
            if any(gt.get("tank") == number for gt in gauge.get("tanks") or []):
                self.show_error(f"Резервуар подключён к уровнемеру {gauge.get('name') or f'Уровнемер {i + 1}'}",
                                "number")
                return
        del tanks[r]
        self._fill_then_changed()


def create_pages() -> list[Page]:
    return [FuelPage(), TanksPage()]
