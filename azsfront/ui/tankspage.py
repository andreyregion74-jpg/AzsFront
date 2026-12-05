"""«Резервуары подробно» (страница второго окна), ручной замер, приём топлива, журнал резервуара.

Показания страница берёт у службы уровнемеров (`gauges.readings()`); обновление по событию `reading` ей присылает
рабочее место (`update_view`). Подтверждения — через `ask_yes(родитель, текст)` (в тестах подменяется)."""

from __future__ import annotations

import traceback
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Callable

import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..levels.base import MATH_NAME, non_math_tanks
from ..levels.calibration import Calibration
from ..levels.journal import Measure, Receipt, TankJournal
from ..levels.service import GaugeService
from ..tanks import sold_between
from . import theme
from .postmodel import fmt_liters, fmt_number

DASH = "—"
NO_DATA = "нет данных"


def ask_yes(parent: QWidget, text: str) -> bool:
    box = QMessageBox(QMessageBox.Question, "Резервуар", text, QMessageBox.Yes | QMessageBox.No, parent)
    box.button(QMessageBox.Yes).setText("Да")
    box.button(QMessageBox.No).setText("Нет")
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


def tank_block_menu(blocked: bool, pos) -> bool:
    """Меню блокировки резервуара (плашка рабочего места и строка «Резервуары подробно»): True — пункт выбран."""
    menu = QMenu()                                          # без родителя: после выбора удаляется
    act = menu.addAction("Разблокировать резервуар" if blocked else "Заблокировать резервуар")
    chosen = menu.exec(pos)
    menu.deleteLater()
    return chosen is act


def _dec(text: str, name: str, negative: bool = False) -> Decimal | None:
    """Число из поля (запятая допустима); пусто — None; не число — ValueError с именем поля."""
    t = text.strip().replace(" ", "").replace(",", ".")
    if not t:
        return None
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"Поле «{name}»: введите число") from None
    if not v.is_finite() or (v < 0 and not negative):
        raise ValueError(f"Поле «{name}»: введите неотрицательное число")
    return v


def _shown(v: Decimal) -> str:
    """Число для поля в принятом виде («6 233,7»); `_dec` читает его обратно (пробелы и запятая допустимы)."""
    return fmt_number(v)


BIG_FONT = 16                # крупный шрифт окон резервуаров (таблица, замер, приём)
FIELD_H = 40                 # высота поля ввода
ROW_H = 40                   # высота строки таблицы «Резервуары подробно»


def tank_title(tank_cfg: dict) -> str:
    """«Резервуар № 3 · АИ-95-К5» — заголовок окон замера и приёма."""
    fuel = str(tank_cfg.get("fuel", "")).strip()
    return f"Резервуар № {tank_cfg.get('number')}" + (f" · {fuel}" if fuel else "")


def _edit(placeholder: str = "") -> QLineEdit:
    e = QLineEdit()
    e.setPlaceholderText(placeholder)
    e.setFont(theme.num_font(BIG_FONT))
    e.setMinimumHeight(theme.px(FIELD_H))
    e.setMinimumWidth(theme.px(180))
    e.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return e


def _ro(e: QLineEdit, on: bool = True) -> QLineEdit:
    e.setReadOnly(on)
    return e


class _Base(QDialog):
    """Общее: ошибка в строке под полями, «Записать» / «Отмена», `result()` после успешного `_accept`."""
    ask_yes = staticmethod(ask_yes)

    def __init__(self, title: str, tank_cfg: dict | None = None):
        super().__init__()
        self.setWindowTitle(title)
        self.setFont(theme.px_font(BIG_FONT))
        self._result = None
        # заголовок крупно: номер резервуара и топливо — чтобы не ошибиться резервуаром
        self.head = QLabel(tank_title(tank_cfg) if tank_cfg else title)
        self.head.setObjectName("tankHead")
        self.head.setFont(theme.px_font(22, bold=True))
        self.head.setAlignment(Qt.AlignCenter)
        self.head.setStyleSheet(f"QLabel#tankHead{{background:{theme.tok('ptitle-bg')};color:{theme.tok('ptitle-text')};"
                                f"border-radius:{theme.px(8)}px;padding:{theme.px(10)}px {theme.px(16)}px;}}")
        self.after_save: Callable[[], None] | None = None   # после успешной записи; его сбой запись не отменяет
        self.form = QFormLayout()
        self.form.setVerticalSpacing(theme.px(10))
        self.form.setHorizontalSpacing(theme.px(16))
        self.form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {theme.tok('red_msg')[0]};")
        self.ok_btn = QPushButton("Записать")
        self.cancel_btn = QPushButton("Отмена")
        for b in (self.ok_btn, self.cancel_btn):
            b.setFont(theme.button_font(BIG_FONT))
            b.setMinimumSize(theme.px(150), theme.px(48))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.ok_btn)
        row.addWidget(self.cancel_btn)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(theme.px(20), theme.px(16), theme.px(20), theme.px(16))
        self.lay.setSpacing(theme.px(14))
        self.lay.addWidget(self.head)
        self.lay.addLayout(self.form)
        self.lay.addWidget(self.error_label)
        self.lay.addLayout(row)
        self.ok_btn.clicked.connect(self._accept)
        self.cancel_btn.clicked.connect(self.reject)

    def showEvent(self, e) -> None:  # noqa: N802
        """Подписи полей — по центру высоты крупного поля (иначе Qt прижимает их к верху)."""
        for i in range(self.form.rowCount()):
            item = self.form.itemAt(i, QFormLayout.LabelRole)
            w = item.widget() if item is not None else None
            if isinstance(w, QLabel):
                w.setMinimumHeight(theme.px(FIELD_H))
                w.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        super().showEvent(e)

    def result(self):  # noqa: D102 — итог после «Записать»; None — не записано
        return self._result

    def _saved(self) -> None:
        if self.after_save is not None:
            try:
                self.after_save()
            except Exception:  # noqa: BLE001 — запись уже в базе: повторять её нельзя
                traceback.print_exc()

    def _fail(self, text: str) -> None:
        self._result = None
        self.error_label.setText(text)

    def _accept(self) -> None:
        raise NotImplementedError


class MeasureDialog(_Base):
    """Ручной замер. С градуировкой вводится уровень (мм), объём считается; без — вводится объём, уровень серый."""

    def __init__(self, tank_cfg: dict, calc_l: Decimal | None, base: bool, user: str = "",
                 save: Callable[[Measure], None] | None = None):
        super().__init__(f"Ручной замер — резервуар {tank_cfg.get('number')} {tank_cfg.get('fuel', '')}", tank_cfg)
        self.setMinimumWidth(theme.px(520))
        self.tank = int(tank_cfg["number"])
        self.cal = Calibration.from_tank(tank_cfg)
        self.calc_l, self.base, self.user, self.save = calc_l, base, user, save
        has = self.cal is not None
        self.level_edit, self.water_mm_edit = _edit("мм"), _edit("мм")
        self.volume_edit, self.water_l_edit = _edit("л"), _edit("л")
        self.density_edit, self.temp_edit = _edit("кг/м³"), _edit("°C")
        self.level_edit.setEnabled(has)                     # без градуировки уровень серый
        self.water_mm_edit.setEnabled(has)
        _ro(self.volume_edit, has)                          # с градуировкой объём и вода в литрах — вычисляемые
        _ro(self.water_l_edit, has)
        self.calc_label, self.diff_label = QLabel(), QLabel()
        for lb in (self.calc_label, self.diff_label):
            lb.setFont(theme.num_font(BIG_FONT, bold=True))
            lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            lb.setMinimumHeight(theme.px(FIELD_H))
        sub = QLabel("Ручной замер")
        sub.setStyleSheet(f"color:{theme.tok('text_muted')};")
        self.form.addRow(sub)
        self.form.addRow("Уровень, мм", self.level_edit)
        self.form.addRow("Вода, мм", self.water_mm_edit)
        self.form.addRow("Объём, л", self.volume_edit)
        self.form.addRow("Вода, л", self.water_l_edit)
        self.form.addRow("Плотность, кг/м³", self.density_edit)
        self.form.addRow("Температура, °C", self.temp_edit)
        self.form.addRow("Расчётный остаток", self.calc_label)
        self.form.addRow("Расхождение", self.diff_label)
        for e in (self.level_edit, self.water_mm_edit, self.volume_edit, self.water_l_edit):
            e.textChanged.connect(self._recalc)
        self._recalc()

    def _recalc(self) -> None:
        """Объём и вода в литрах по уровню (с градуировкой), затем расхождение с расчётным остатком."""
        if self.cal is not None:
            try:
                level, water_mm = _dec(self.level_edit.text(), "Уровень, мм"), _dec(self.water_mm_edit.text(), "Вода, мм")
            except ValueError:
                level = water_mm = None
            water_l = self.cal.volume(water_mm)[0] if water_mm is not None else None
            self.water_l_edit.setText("" if water_l is None else _shown(water_l))
            if level is None:
                self.volume_edit.setText("")
            else:
                total = self.cal.volume(level)[0]               # уровень метршотка включает воду на дне
                self.volume_edit.setText(_shown(max(Decimal(0), total - (water_l or Decimal(0)))))
        self.calc_label.setText(f"{fmt_liters(self.calc_l)} л" if self.calc_l is not None else DASH)
        try:
            vol = _dec(self.volume_edit.text(), "Объём, л")
        except ValueError:
            vol = None
        if vol is None or self.calc_l is None:
            self.diff_label.setText(DASH)
        else:
            self.diff_label.setText(f"{fmt_liters(vol - self.calc_l)} л")

    def _out_of_table(self, level: Decimal) -> str | None:
        if self.cal is None:
            return None
        if level > self.cal.max_level_mm:
            return f"Уровень выше таблицы (max {self.cal.max_level_mm // 10} см). Записать?"
        if level < self.cal.points[0][0]:
            return f"Уровень ниже таблицы (min {self.cal.points[0][0] // 10} см). Записать?"
        return None

    def build(self) -> Measure:
        """Замер из полей; ValueError с текстом для оператора."""
        level = _dec(self.level_edit.text(), "Уровень, мм") if self.cal is not None else None
        water_mm = _dec(self.water_mm_edit.text(), "Вода, мм") if self.cal is not None else None
        volume = _dec(self.volume_edit.text(), "Объём, л")
        water_l = _dec(self.water_l_edit.text(), "Вода, л")
        density, temp = _dec(self.density_edit.text(), "Плотность"), _dec(self.temp_edit.text(), "Температура", True)
        if volume is None:
            raise ValueError("Введите уровень" if self.cal is not None else "Введите объём, л")
        q = lambda v: None if v is None else int(v.quantize(Decimal(1), rounding=ROUND_HALF_UP))  # noqa: E731
        return Measure(tank=self.tank, at=datetime.now(), user=self.user, volume_l=volume, level_mm=q(level),
                       water_mm=q(water_mm), water_l=water_l, density=density, temperature=temp,
                       calc_l=self.calc_l, diff_l=None if self.calc_l is None else volume - self.calc_l,
                       base=self.base)

    def _accept(self) -> None:
        self.error_label.clear()
        try:
            m = self.build()
            level = _dec(self.level_edit.text(), "Уровень, мм") if self.cal is not None else None
        except ValueError as e:
            self._fail(str(e))
            return
        warn = self._out_of_table(level) if level is not None else None
        if warn is not None and not type(self).ask_yes(self, warn):
            self._result = None
            return
        if self.save is not None:
            try:
                self.save(m)
            except Exception as e:  # noqa: BLE001 — база не записала: диалог остаётся
                traceback.print_exc()
                self._result = None
                QMessageBox.warning(self, "Резервуар", f"Замер не записан: {e}")
                return
        self._result = m
        self._saved()
        self.accept()


class ReceiptDialog(_Base):
    """Приём топлива. Начало слива — момент открытия диалога. Данные по ТТН сами подставляются в «Принято»,
    плотность и температуру, пока оператор не поправил их вручную."""

    def __init__(self, tank_cfg: dict, started_at: datetime, sold: Callable[[datetime, datetime], Decimal],
                 measure: Callable[[], Measure | None], user: str = "",
                 save: Callable[[Receipt, Measure | None, Measure | None], None] | None = None,
                 limit_l: Decimal | None = None, stock_l: Decimal | None = None):
        super().__init__(f"Приём топлива — резервуар {tank_cfg.get('number')} {tank_cfg.get('fuel', '')}", tank_cfg)
        self.setMinimumWidth(theme.px(560))
        self.tank = int(tank_cfg["number"])
        self.started_at, self.sold_fn, self.measure_fn, self.user, self.save = started_at, sold, measure, user, save
        self.limit_l, self.stock_l = limit_l, stock_l       # предел налива (capacity × fill_limit) и остаток до слива
        self.before: Measure | None = None
        self.after: Measure | None = None
        self.sold_l = Decimal(0)
        self._filling = False
        self._manual = {"accepted": False, "density": False, "temp": False}
        self.ttn_l_edit, self.ttn_density_edit = _edit("л"), _edit("кг/м³")
        self.ttn_temp_edit, self.ttn_mass_edit = _edit("°C"), _edit("кг")
        self.accepted_edit, self.density_edit, self.temp_edit = _edit("л"), _edit("кг/м³"), _edit("°C")
        self.btn_before, self.btn_after = QPushButton("Замер до"), QPushButton("Замер после")
        self.before_label, self.after_label, self.sold_label = QLabel(DASH), QLabel(DASH), QLabel()
        self.form.addRow(QLabel("Данные по ТТН"))
        self.form.addRow("Литры", self.ttn_l_edit)
        self.form.addRow("Плотность", self.ttn_density_edit)
        self.form.addRow("Температура", self.ttn_temp_edit)
        self.form.addRow("Масса, кг", self.ttn_mass_edit)
        self.form.addRow(self.btn_before, self.before_label)
        self.form.addRow(self.btn_after, self.after_label)
        self.form.addRow("Продано за время слива", self.sold_label)
        self.form.addRow("Принято, л", self.accepted_edit)
        self.form.addRow("Плотность приёма", self.density_edit)
        self.form.addRow("Температура приёма", self.temp_edit)
        self.ttn_l_edit.textChanged.connect(lambda t: self._fill("accepted", self.accepted_edit, t))
        self.ttn_density_edit.textChanged.connect(lambda t: self._fill("density", self.density_edit, t))
        self.ttn_temp_edit.textChanged.connect(lambda t: self._fill("temp", self.temp_edit, t))
        for key, e in (("accepted", self.accepted_edit), ("density", self.density_edit), ("temp", self.temp_edit)):
            e.textChanged.connect(lambda _t, k=key: self._edited(k))
        self.btn_before.clicked.connect(lambda: self._take("before"))
        self.btn_after.clicked.connect(lambda: self._take("after"))
        self._recalc()

    # --- автоподстановка ---
    def _set(self, e: QLineEdit, text: str) -> None:
        self._filling = True
        try:
            e.setText(text)
        finally:
            self._filling = False

    def _edited(self, key: str) -> None:
        if not self._filling:
            self._manual[key] = True

    def _both(self) -> bool:
        return self.before is not None and self.after is not None

    def _fill(self, key: str, target: QLineEdit, text: str) -> None:
        if not text.strip() or self._manual[key] or (key == "accepted" and self._both()):
            return
        self._set(target, text.strip())

    def free_l(self) -> Decimal | None:
        """Свободно под приём: предел − остаток до слива (замер «до» или показание) + продано за слив."""
        stock = self.before.volume_l if self.before is not None else self.stock_l
        if self.limit_l is None or stock is None:
            return None
        return self.limit_l - stock + self.sold_l

    # --- замеры и расчёт ---
    def _take(self, which: str) -> None:
        m = self.measure_fn()
        if m is None:
            return
        setattr(self, which, m)
        label = self.before_label if which == "before" else self.after_label
        label.setText(f"{fmt_liters(m.volume_l)} л")
        self._recalc()

    def _recalc(self, end: datetime | None = None) -> None:
        if end is None:
            end = self.after.at if self.after is not None else datetime.now()
        try:
            self.sold_l = Decimal(self.sold_fn(self.started_at, end))
            self.sold_label.setText(f"{fmt_liters(self.sold_l)} л")
        except Exception:  # noqa: BLE001 — журнал недоступен: продано неизвестно
            traceback.print_exc()
            self.sold_l = Decimal(0)
            self.sold_label.setText(DASH)
        both = self._both()
        self.accepted_edit.setReadOnly(both)
        if both:
            self._set(self.accepted_edit, _shown(self.after.volume_l - self.before.volume_l + self.sold_l))

    def _accept(self) -> None:
        self.error_label.clear()
        try:
            accepted = _dec(self.accepted_edit.text(), "Принято, л")
            doc = (_dec(self.ttn_l_edit.text(), "ТТН, литры"), _dec(self.ttn_density_edit.text(), "ТТН, плотность"),
                   _dec(self.ttn_temp_edit.text(), "ТТН, температура", True), _dec(self.ttn_mass_edit.text(), "ТТН, масса"))
            density, temp = _dec(self.density_edit.text(), "Плотность приёма"), \
                _dec(self.temp_edit.text(), "Температура приёма", True)
        except ValueError as e:
            self._fail(str(e))
            return
        if accepted is None or accepted <= 0:
            self._fail("Введите, сколько принято, л (или данные ТТН / замеры до и после)")
            return
        now = datetime.now()                                # одна отметка для конца слива, «продано» и приёма
        at = self.after.at if self.after is not None else now
        self._recalc(at)
        if self._both():
            accepted = self.after.volume_l - self.before.volume_l + self.sold_l
        r = Receipt(tank=self.tank, started_at=self.started_at, at=at, user=self.user,
                    accepted_l=accepted, doc_l=doc[0], doc_density=doc[1], doc_temperature=doc[2],
                    doc_mass_kg=doc[3], sold_l=self.sold_l, density=density, temperature=temp)
        free = self.free_l()
        if free is not None and accepted > free and not type(self).ask_yes(
                self, f"Принято {fmt_liters(accepted)} л больше свободного объёма {fmt_liters(max(free, Decimal(0)))} л. "
                      f"Записать?"):
            self._result = None
            return
        if self.save is not None:
            try:
                self.save(r, self.before, self.after)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self._result = None
                QMessageBox.warning(self, "Резервуар", f"Приём не записан: {e}")
                return
        self._result = (r, self.before, self.after)
        self._saved()
        self.accept()


def _kind_text(e) -> str:
    if isinstance(e, Measure):
        return "Замер"
    if isinstance(e, Receipt):
        return "Приём"
    return "Блокировка" if e.blocked else "Разблокировка"


class TankLogDialog(QDialog):
    """Последние замеры, приёмы и блокировки резервуара: дата, вид, литры, расхождение, кто."""
    COLS = ["Дата", "Вид", "Литры", "Расхождение", "Кто"]

    def __init__(self, tank: int, events: list):
        super().__init__()
        self.setWindowTitle(f"Журнал резервуара {tank}")
        self.table = QTableWidget(len(events), len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        for i, e in enumerate(events):
            litres = fmt_liters(e.volume_l) if isinstance(e, Measure) else \
                fmt_liters(e.accepted_l) if isinstance(e, Receipt) else DASH
            diff = fmt_liters(e.diff_l) if isinstance(e, Measure) and e.diff_l is not None else DASH
            for j, text in enumerate([f"{e.at:%d.%m.%Y %H:%M}", _kind_text(e), litres, diff, e.user]):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        close = QPushButton("Закрыть")
        close.clicked.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(self.table)
        lay.addWidget(close)
        self.resize(640, 400)


def open_receipts(win: QWidget) -> list[int]:
    """Резервуары, по которым открыто окно приёма (идёт слив) — незавершённая операция рабочего места."""
    return sorted({d.tank for d in win.findChildren(ReceiptDialog) if d.isVisible()})


class TanksDetailPage(QWidget):
    COLS = ["№", "Марка", "Уровнемер", "Уровень, мм", "Объём, л", "Вода, мм / л", "Плотность", "Темп., °C",
            "Масса, кг", "Свободно, л", "Время", "Состояние"]

    def __init__(self, config: dict, gauges: GaugeService, tank_journal: TankJournal, fill_limit: int,
                 user: Callable[[], str], toggle_block: Callable[[int], None], tech_names: set[str], journal):
        super().__init__()
        self.config, self.gauges, self.tj, self.fill_limit = config, gauges, tank_journal, fill_limit
        self.user, self.toggle_block, self.tech_names, self.journal = user, toggle_block, tech_names, journal
        self._tanks = [t for t in config.get("tanks") or []]
        lay = QVBoxLayout(self)
        self.table = QTableWidget(len(self._tanks), len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setFont(theme.num_font(BIG_FONT))        # крупно: читается с места оператора
        self.table.horizontalHeader().setFont(theme.px_font(BIG_FONT - 1, bold=True))
        self.table.horizontalHeader().setMinimumHeight(theme.px(ROW_H))
        self.table.verticalHeader().setDefaultSectionSize(theme.px(ROW_H + 8))
        self.table.setWordWrap(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context)
        lay.addWidget(self.table, 1)
        self.btn_measure, self.btn_receipt, self.btn_log = (QPushButton("Ручной замер"), QPushButton("Приём"),
                                                            QPushButton("Журнал"))
        row = QHBoxLayout()
        for b in (self.btn_measure, self.btn_receipt, self.btn_log):
            b.setFont(theme.button_font(BIG_FONT))
            b.setMinimumSize(theme.px(170), theme.px(48))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.btn_measure.clicked.connect(lambda: self._run(self.make_measure_dialog))
        self.btn_receipt.clicked.connect(lambda: self._run(self.make_receipt_dialog))
        self.btn_log.clicked.connect(self.show_log)
        self.update_view()
        if self._tanks:
            self.table.selectRow(0)

    # --- таблица ---
    def _cfg(self, tank: int) -> dict:
        return next(t for t in self._tanks if int(t["number"]) == tank)

    def selected_tank(self) -> int | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        i = rows[0].row() if rows else self.table.currentRow()
        return int(self._tanks[i]["number"]) if 0 <= i < len(self._tanks) else None

    def update_view(self) -> None:
        """Перерисовать таблицу по показаниям службы (из кэша, без опроса)."""
        readings, alarms = self.gauges.readings(), self.gauges.alarms()
        blocked, special = self.tj.blocked(), non_math_tanks(self.config)
        for i, t in enumerate(self._tanks):
            n = int(t["number"])
            r = readings.get(n)
            ok = r is not None and r.ok
            cells = [str(n), str(t.get("fuel", "")), special.get(n, MATH_NAME)]
            state = [a.text for a in alarms if a.tank == n and a.kind != "offline"]
            if r is None:
                cells += [DASH] * 7 + [DASH]
                state.insert(0, NO_DATA)
            else:
                vol = r.volume_l if ok else None
                free = max(Decimal(0), Decimal(str(t["capacity"])) * self.fill_limit / 100 - vol) \
                    if vol is not None and t.get("capacity") is not None else None
                water = DASH if r.water_mm is None and r.water_l is None else \
                    f"{DASH if r.water_mm is None else fmt_number(r.water_mm, 0)} / " \
                    f"{DASH if r.water_l is None else fmt_liters(r.water_l)}"
                cells += [DASH if r.level_mm is None else fmt_number(r.level_mm, 0),
                          DASH if vol is None else fmt_liters(vol), water,
                          DASH if r.density is None else fmt_number(r.density, 1),
                          DASH if r.temperature is None else fmt_number(r.temperature, 1),
                          DASH if r.mass_kg is None else fmt_number(r.mass_kg, 1),
                          DASH if free is None else fmt_liters(free), f"{r.at:%H:%M:%S}"]
                if not ok:
                    state.insert(0, r.text or "нет связи")
            alarm = bool(state)                     # тревога / нет связи — красным; только блокировка — серым
            if n in blocked:
                state.append("заблокирован")
            cells.append("; ".join(state))
            for j, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if j >= 3 and j != 11:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if j in (0, 1):                         # номер и топливо — жирно: резервуар видно сразу
                    it.setFont(theme.num_font(BIG_FONT + 2, bold=True))
                    it.setTextAlignment(Qt.AlignCenter if j == 0 else Qt.AlignLeft | Qt.AlignVCenter)
                if state and j == 11:
                    it.setForeground(QColor(theme.tok("red_msg")[0] if alarm else theme.tok("text_muted")))
                self.table.setItem(i, j, it)
        self.table.resizeColumnsToContents()
        for j in range(self.table.columnCount() - 1):         # воздух в ячейках крупной таблицы
            self.table.setColumnWidth(j, self.table.columnWidth(j) + theme.px(6))
        self.table.horizontalHeader().setStretchLastSection(True)   # «Состояние» — до правого края страницы

    def _context(self, pos) -> None:
        """Правый щелчок по строке: то же меню блокировки, что у плашки (блокировку рабочее место подтвердит)."""
        i = self.table.rowAt(pos.y())
        if 0 <= i < len(self._tanks):
            self.table.selectRow(i)
            tank = int(self._tanks[i]["number"])
            if tank_block_menu(tank in self.tj.blocked(), self.table.viewport().mapToGlobal(pos)):
                self.toggle_block(tank)
                self.update_view()

    # --- диалоги ---
    def _calc_l(self, tank: int) -> Decimal | None:
        r = self.gauges.readings().get(tank)
        return r.volume_l if r is not None and r.ok else None

    def make_measure_dialog(self, tank: int) -> MeasureDialog:
        """Диалог замера с записью: по «Записать» замер идёт в журнал, затем внеочередной пересчёт."""
        d = MeasureDialog(self._cfg(tank), self._calc_l(tank), tank not in non_math_tanks(self.config),
                          user=self.user())

        def save(m: Measure) -> None:
            self.tj.add_measure(m)
        d.save = save
        d.after_save = self._refresh_after_write
        return d

    def _sub_measure(self, tank: int, parent: QWidget | None = None) -> Measure | None:
        """Замер «до» / «после» внутри приёма: пишется вместе с приёмом. Расчётного остатка и расхождения нет —
        текущее показание не знает об идущем приёме (иначе вся поставка ушла бы в «Расхождение»).
        Модален только к окну приёма: рабочее место остаётся доступным."""
        d = MeasureDialog(self._cfg(tank), None, tank not in non_math_tanks(self.config), user=self.user())
        if parent is not None:
            d.setParent(parent, d.windowFlags() | Qt.Dialog)
            d.setWindowModality(Qt.WindowModal)
        d.exec()
        return d.result()

    def make_receipt_dialog(self, tank: int) -> ReceiptDialog:
        def sold(start: datetime, end: datetime) -> Decimal:
            return sold_between(self.config, self.journal, self.tech_names, tank, start, end)

        def save(r: Receipt, before: Measure | None, after: Measure | None) -> None:
            self.tj.add_receipt_with_measures(r, before, after)     # одной транзакцией
        cfg = self._cfg(tank)
        limit = Decimal(str(cfg["capacity"])) * self.fill_limit / 100 if cfg.get("capacity") is not None else None
        d = ReceiptDialog(cfg, datetime.now(), sold, lambda: self._sub_measure(tank, d),
                          user=self.user(), save=save, limit_l=limit, stock_l=self._calc_l(tank))
        d.after_save = self._refresh_after_write
        return d

    def _refresh_after_write(self) -> None:
        self.gauges.refresh()
        if shiboken6.isValid(self.table):          # страницу могли закрыть, пока шёл слив
            self.update_view()

    def _run(self, make) -> QDialog | None:
        """Замер / приём выбранного резервуара — немодально (слив идёт 20–60 мин, посты обслуживаются),
        родитель — окно рабочего места; второй такой же диалог того же резервуара не открывается — поднимается первый."""
        tank = self.selected_tank()
        if tank is None:
            return None
        win = self.window()
        d = make(tank)
        for old in win.findChildren(type(d)):
            if old is not d and getattr(old, "tank", None) == tank and old.isVisible():
                d.deleteLater()
                old.raise_()
                old.activateWindow()
                return old
        d.setParent(win, d.windowFlags() | Qt.Dialog)
        d.setWindowModality(Qt.NonModal)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.show()
        return d

    def show_log(self) -> None:
        tank = self.selected_tank()
        if tank is not None:
            TankLogDialog(tank, self.tj.events(tank, 50)).exec()
