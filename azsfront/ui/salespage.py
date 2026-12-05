"""Окно «Продажи» рабочего места: наливы за смену или период с фильтрами и итогами."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDateTimeEdit, QDialog, QGridLayout, QGroupBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..bases import cashless_names
from ..reports import pdf_out
from ..reports.doc import Doc, cell_text, is_wide
from ..reports.html_out import to_html
from ..reports.tech_act import default_period
from ..reports.xlsx_out import save_xlsx
from ..sales.archive import COLS, SORTS, Filters, archive_doc, choices, load, row_values, select, totals
from .postmodel import fmt_liters, fmt_money
from .theme import px, tok

ALL = "[все]"
RELOAD_PAUSE_MS = 400       # пауза после правки даты периода до чтения журнала
FIT_ROWS = 500              # до стольких строк ширина столбцов подгоняется по содержимому
KINDS = {"bases": "Основание", "fuels": "Топливо", "pumps": "ТРК"}


def _compact(b: QPushButton, width: int | None = None) -> QPushButton:
    """Кнопка высотой строки ввода (тема задаёт кнопкам высоту под палец — фильтры не влезали в экран)."""
    b.setStyleSheet("min-height: 0px; padding: 1px 8px;")
    b.setFixedHeight(max(QLineEdit().sizeHint().height(), px(28)))
    if width:
        b.setFixedWidth(width)
    return b


def _toggle(text: str, on: bool = False) -> QPushButton:
    b = _compact(QPushButton(text))
    b.setCheckable(True)
    b.setChecked(on)
    return b


class PickDialog(QDialog):
    """Выбор нескольких значений флажками; отмечены все или ни одного — «[все]» (пустое множество)."""

    def __init__(self, title: str, values: list, chosen: set, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.list = QListWidget()
        for v in values:
            it = QListWidgetItem(str(v))
            it.setData(Qt.UserRole, v)
            it.setCheckState(Qt.Checked if v in chosen else Qt.Unchecked)
            self.list.addItem(it)
        buttons = QHBoxLayout()
        for text, slot in (("Все", lambda: self._mark(Qt.Checked)), ("Ни одного", lambda: self._mark(Qt.Unchecked)),
                           ("OK", self.accept), ("Отмена", self.reject)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            buttons.addWidget(b)
        lay = QVBoxLayout(self)
        lay.addWidget(self.list)
        lay.addLayout(buttons)

    def _items(self) -> list[QListWidgetItem]:
        return [self.list.item(i) for i in range(self.list.count())]

    def _mark(self, state) -> None:
        for it in self._items():
            it.setCheckState(state)

    def chosen(self) -> set:
        on = {it.data(Qt.UserRole) for it in self._items() if it.checkState() == Qt.Checked}
        return set() if len(on) == self.list.count() else on


class SalesPage(QWidget):
    def __init__(self, journal, config: dict, bases: list, tanks: list,
                 shift_period: tuple[datetime, datetime] | None, station: str, by: str, pdf_dir: str,
                 now: datetime | None = None):
        super().__init__()
        self.journal, self.config, self.bases, self.tanks = journal, config, bases, tanks
        self.station, self.by, self.pdf_dir = station, by, Path(pdf_dir)
        self.cashless_set = cashless_names(bases)
        self.shift_span = shift_period or default_period((now or datetime.now()).replace(microsecond=0))
        self.filters = Filters()
        self.rows = []

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels([c.title for c in COLS])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.total_label = QLabel()
        self.info = QLabel()

        params = QGroupBox("Дополнительные параметры")
        grid = QGridLayout(params)
        self.choice_edit: dict[str, QLineEdit] = {}
        self.pick_button: dict[str, QPushButton] = {}
        for row, (kind, title) in enumerate(KINDS.items()):
            edit = QLineEdit(ALL)
            edit.setReadOnly(True)
            pick, clear = _compact(QPushButton("…"), px(48)), _compact(QPushButton("[]"), px(48))
            pick.clicked.connect(lambda _=False, k=kind: self._pick(k))
            clear.clicked.connect(lambda _=False, k=kind: self.reset_choice(k))
            self.choice_edit[kind], self.pick_button[kind] = edit, pick
            grid.addWidget(QLabel(title), row, 0)
            grid.addWidget(edit, row, 1)
            grid.addWidget(pick, row, 2)
            grid.addWidget(clear, row, 3)
        grid.setColumnStretch(1, 1)

        # флажки — кнопки-переключатели: у QCheckBox в тёмной теме не видно пустого квадрата
        picks = QGroupBox("Отбор")
        pg = QGridLayout(picks)
        self.sort = QComboBox()
        for key, text in SORTS.items():
            self.sort.addItem(text, key)
        self.overfill, self.underfill = _toggle("Переливы"), _toggle("Недоливы")
        self.cash, self.cashless = _toggle("Наличный расчёт", True), _toggle("Безналичный расчёт", True)
        pg.addWidget(QLabel("Сортировка"), 0, 0)
        pg.addWidget(self.sort, 0, 1)
        pg.addWidget(self.overfill, 1, 0)
        pg.addWidget(self.underfill, 1, 1)
        pg.addWidget(self.cash, 2, 0)
        pg.addWidget(self.cashless, 2, 1)

        span = QGroupBox("Период данных")
        self.by_shift, self.by_period = _toggle("За смену", True), _toggle("За период")
        mode = QButtonGroup(self)
        mode.setExclusive(True)
        for b in (self.by_shift, self.by_period):
            mode.addButton(b)
        self.start, self.end = QDateTimeEdit(QDateTime(self.shift_span[0])), QDateTimeEdit(QDateTime(self.shift_span[1]))
        for e in (self.start, self.end):
            e.setDisplayFormat("dd.MM.yyyy HH:mm")
            e.setCalendarPopup(True)
            e.setEnabled(False)
        sl = QHBoxLayout(span)
        sl.addWidget(self.by_shift)
        sl.addWidget(self.by_period)
        sl.addWidget(QLabel("с"))
        sl.addWidget(self.start)
        sl.addWidget(QLabel("по"))
        sl.addWidget(self.end)
        sl.addStretch(1)

        self.btn_print, self.btn_pdf, self.btn_excel = QPushButton("Печать"), QPushButton("PDF"), QPushButton("Excel")
        out = QHBoxLayout()
        out.addWidget(span, 1)
        for b in (self.btn_print, self.btn_pdf, self.btn_excel):
            out.addWidget(b)

        filters = QHBoxLayout()
        filters.addWidget(params, 3)
        filters.addWidget(picks, 2)
        sums = QHBoxLayout()
        sums.addWidget(self.total_label)
        sums.addWidget(self.info, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.table, 1)
        lay.addLayout(sums)
        lay.addLayout(filters)
        lay.addLayout(out)

        for b in (self.cash, self.cashless, self.overfill, self.underfill):
            b.toggled.connect(self._filters_changed)
        self.sort.currentIndexChanged.connect(self._filters_changed)
        self.by_period.toggled.connect(self._period_mode)
        self.reload_timer = QTimer(self)             # дата набирается по сегментам — читать журнал после паузы
        self.reload_timer.setSingleShot(True)
        self.reload_timer.setInterval(RELOAD_PAUSE_MS)
        self.reload_timer.timeout.connect(self.reload)
        for e in (self.start, self.end):
            e.dateTimeChanged.connect(self.reload_timer.start)
        self.btn_print.clicked.connect(self.print_report)
        self.btn_pdf.clicked.connect(self.save_pdf)
        self.btn_excel.clicked.connect(self.save_excel)
        self.reload()

    # --- период и чтение
    def period(self) -> tuple[datetime, datetime]:
        if not self.by_period.isChecked():
            return self.shift_span
        a = self.start.dateTime().toPython().replace(microsecond=0)
        b = self.end.dateTime().toPython().replace(microsecond=0)
        return (a, b) if a <= b else (b, a)

    def _period_mode(self) -> None:
        for e in (self.start, self.end):
            e.setEnabled(self.by_period.isChecked())
        self.reload()

    def reload(self) -> None:
        self.reload_timer.stop()
        start, end = self.period()
        try:
            self.rows = load(self.journal, start, end, self.config, self.tanks)
        except Exception as e:  # noqa: BLE001 — окно не падает, причина видна
            self.rows = []
            self.info.setText(f"Не удалось прочитать наливы: {e}")
        else:
            self.info.setText("")
        self.rebuild()

    # --- фильтры
    def _filters_changed(self) -> None:
        self.filters = replace(self.filters, cash=self.cash.isChecked(), cashless=self.cashless.isChecked(),
                               overfill=self.overfill.isChecked(), underfill=self.underfill.isChecked(),
                               sort=self.sort.currentData() or "time")
        self.rebuild()

    def set_choice(self, kind: str, values: set) -> None:
        self.filters = replace(self.filters, **{kind: frozenset(values)})
        self.choice_edit[kind].setText(", ".join(str(v) for v in sorted(values)) if values else ALL)
        self.rebuild()

    def reset_choice(self, kind: str) -> None:
        self.set_choice(kind, set())

    def ask_pick(self, title: str, values: list, chosen: set) -> set | None:
        dlg = PickDialog(title, values, chosen, self)
        return dlg.chosen() if dlg.exec() == QDialog.Accepted else None

    def _pick(self, kind: str) -> None:
        values = dict(zip(KINDS, choices(self.rows, self.config, self.bases)))[kind]
        got = self.ask_pick(KINDS[kind], values, set(getattr(self.filters, kind)))
        if got is not None:
            self.set_choice(kind, got)

    # --- таблица
    def shown(self):
        return select(self.rows, self.filters, self.cashless_set)

    def rebuild(self) -> None:
        rows = self.shown()
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(rows))
        red, yellow = tok("red_msg"), tok("yellow_msg")
        for i, r in enumerate(rows):
            colors = red if r.overfill else yellow if r.underfill else None
            for c, (col, v) in enumerate(zip(COLS, row_values(r))):
                it = QTableWidgetItem(cell_text(v, col.kind))
                if col.kind != "text":
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if colors:
                    it.setBackground(QBrush(QColor(colors[0])))
                    it.setForeground(QBrush(QColor(colors[1])))
                self.table.setItem(i, c, it)
        if len(rows) <= FIT_ROWS:                   # на длинном периоде мерить все строки — секунды
            self.table.resizeColumnsToContents()
        self.table.setUpdatesEnabled(True)
        t = totals(rows)
        self.total_label.setText(
            f"Наливов: {t.count} · З. литры {fmt_liters(t.order_volume)} · З. сумма {fmt_money(t.order_amount)} · "
            f"Ф. литры {fmt_liters(t.volume)} · Ф. сумма {fmt_money(t.amount)} · Скидка {fmt_money(t.discount)}")

    # --- вывод
    def doc(self) -> Doc:
        rows = self.shown()
        start, end = self.period()
        return archive_doc(rows, totals(rows), self.filters, self.station, start, end, self.by,
                           datetime.now().replace(microsecond=0))

    def print_report(self) -> None:
        doc = self.doc()
        pdf_out.print_html(to_html(doc), self, is_wide(doc))

    def _save(self, ext: str, write) -> Path | None:
        doc = self.doc()
        path = self.pdf_dir / f"{doc.file_stem}.{ext}"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write(doc, path)
        except OSError as e:
            self.info.setText(f"Не сохранено: {e}")
            return None
        self.info.setText(f"Сохранено: {path}")
        return path

    def save_pdf(self) -> Path | None:
        return self._save("pdf", lambda doc, path: pdf_out.save_pdf(to_html(doc), path, is_wide(doc)))

    def save_excel(self) -> Path | None:
        return self._save("xlsx", save_xlsx)
