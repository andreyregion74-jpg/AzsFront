"""Страница «Отчёты» окна «Смена» (раздел 7 спецификации): список отчётов из каталога, отбор «с смены … по смену»,
предпросмотр, «Печать · PDF · Excel», строка сообщения, «Назад» (Esc).

Данные страница берёт через функции конструктора при каждом построении (журналы, конфиг, папку, права) и не хранит.
Окно «Сохранить как» — статическое `ask_save` (в тестах подменяется)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QListWidget, QPushButton,
                               QStackedWidget, QTextBrowser, QVBoxLayout, QWidget)

from ..reports import catalog, pdf_out
from ..reports.doc import Doc, is_wide
from ..reports.html_out import to_html
from ..reports.period import Ctx, Period, make_period
from ..reports.xlsx_out import save_xlsx
from ..shift.model import Shift
from ..users.rights import deny_text
from . import theme
from .pagepreview import PagePreview

SAVED = "Сохранено: {path}"
NOT_SAVED = "Не сохранено: {text}"
NOT_BUILT = "Отчёт не построен: {text}"
PDF_FILTER, XLSX_FILTER = "PDF (*.pdf)", "Excel (*.xlsx)"


def ask_save(parent, path: Path, filt: str) -> Path | None:
    """Окно «Сохранить как» с готовым именем в папке отчётов; None — отмена."""
    name, _ = QFileDialog.getSaveFileName(parent, "Сохранить отчёт", str(path), filt)
    return Path(name) if name else None


def shift_text(s: Shift) -> str:
    """Пункт списка смен: «№ N от дд.мм.гггг чч:мм», у открытой — «(открыта)»."""
    text = f"№ {s.number} от {datetime.fromisoformat(s.opened_at):%d.%m.%Y %H:%M}"
    return f"{text} (открыта)" if s.is_open else text


class ReportsPage(QWidget):
    back = Signal()

    ask_save = staticmethod(ask_save)       # (parent, путь по умолчанию, фильтр) -> выбранный путь | None

    def __init__(self, make_ctx: Callable[[], Ctx], shifts: Callable[[], list[Shift]],
                 own: Callable[[], Shift | None], folder: Callable[[], Path], can_past: Callable[[], bool],
                 require_past: Callable[[], bool],
                 on_saved: Callable[[str, Period, Path], None] = lambda k, p, path: None):
        super().__init__()
        self.make_ctx, self.shifts, self.own, self.folder = make_ctx, shifts, own, folder
        self.can_past, self.require_past, self.on_saved = can_past, require_past, on_saved
        self.key = "fuel_sales"             # показанный отчёт
        self.picked = "shift"               # последний выбранный (кнопка «Отчёты»); сначала — сменный отчёт
        self._doc: Doc | None = None
        self._html = ""
        self._period: Period | None = None
        self._filling = False               # программное заполнение — без перестройки и вопросов о праве

        self.reports = QListWidget()
        for kind in catalog.REPORTS:
            self.reports.addItem(kind.title)
        self.reports.setMaximumWidth(theme.px(260))
        self.from_box, self.to_box = QComboBox(), QComboBox()
        self.to_label = QLabel("по смену")
        self.preview = QTextBrowser()               # обычные отчёты — текстом
        self.sheet = PagePreview()                  # компактные (сменный) — листами A4, как напечатается
        self.view = QStackedWidget()
        self.view.addWidget(self.preview)
        self.view.addWidget(self.sheet)
        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        self.btn_print, self.btn_pdf, self.btn_excel = QPushButton("Печать"), QPushButton("PDF"), QPushButton("Excel")
        self.btn_back = QPushButton("Назад")

        pick = QHBoxLayout()
        pick.addWidget(QLabel("с смены"))
        pick.addWidget(self.from_box)
        pick.addWidget(self.to_label)
        pick.addWidget(self.to_box)
        pick.addStretch(1)
        right = QVBoxLayout()
        right.addLayout(pick)
        right.addWidget(self.view, 1)
        body = QHBoxLayout()
        body.addWidget(self.reports)
        body.addLayout(right, 1)
        row = QHBoxLayout()
        for b in (self.btn_print, self.btn_pdf, self.btn_excel):
            b.setMinimumHeight(theme.min_button())
            row.addWidget(b)
        row.addWidget(self.info_label, 1)
        self.btn_back.setMinimumHeight(theme.min_button())
        row.addWidget(self.btn_back)
        lay = QVBoxLayout(self)
        lay.addLayout(body, 1)
        lay.addLayout(row)

        self.reports.currentRowChanged.connect(self._on_report)
        self.from_box.currentIndexChanged.connect(self._on_pick)
        self.to_box.currentIndexChanged.connect(self._on_pick)
        self.btn_print.clicked.connect(self.print_report)
        self.btn_pdf.clicked.connect(self.save_pdf)
        self.btn_excel.clicked.connect(self.save_excel)
        self.btn_back.clicked.connect(self.back.emit)
        self._set_ready(False)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key_Escape:
            self.back.emit()
            return
        super().keyPressEvent(e)

    # ---------- отбор ----------

    def open_report(self, key: str, shift: Shift | None = None) -> None:
        """Показать отчёт `key` с отбором на смене `shift` (нет — своя смена): списки смен заново из журнала."""
        self.key = key
        shift = shift or self.own()
        self._filling = True
        try:
            self.reports.setCurrentRow([k.key for k in catalog.REPORTS].index(key))
            for box in (self.from_box, self.to_box):
                box.clear()
                for s in sorted(self.shifts(), key=lambda s: s.number, reverse=True):     # новые сверху
                    box.addItem(shift_text(s), s.id)
            if shift is not None:
                self._select(shift.id, shift.id)
        finally:
            self._filling = False
        self.to_box.setHidden(self._single())
        self.to_label.setHidden(self._single())
        self.update_access()
        self.rebuild()

    def _single(self) -> bool:
        return catalog.BY_KEY[self.key].single

    def _select(self, first: int, last: int) -> None:
        for box, sid in ((self.from_box, first), (self.to_box, last)):
            i = box.findData(sid)
            if i >= 0:
                box.setCurrentIndex(i)

    def _own_id(self) -> int | None:
        own = self.own()
        return own.id if own is not None else None

    def update_access(self) -> None:
        """Без права «Отчёты за прошлые смены» — оба списка серые с подсказкой, отбор — своя смена."""
        can = self.can_past()
        tip = "" if can else deny_text("past_reports")
        for box in (self.from_box, self.to_box):
            box.setEnabled(can)
            box.setToolTip(tip)
        own = self._own_id()
        if not can and own is not None:
            self._filling = True
            try:
                self._select(own, own)
            finally:
                self._filling = False

    def _on_report(self, row: int) -> None:
        if self._filling or row < 0:
            return
        self.key = self.picked = catalog.REPORTS[row].key
        single = self._single()
        self.to_box.setHidden(single)
        self.to_label.setHidden(single)
        if single:                                  # отбор прежний; у отчёта по одной смене «по» = «с»
            self._filling = True
            try:
                self.to_box.setCurrentIndex(self.from_box.currentIndex())
            finally:
                self._filling = False
        self.rebuild()

    def _on_pick(self, _index: int) -> None:
        if self._filling:
            return
        self._filling = True
        try:
            if self._single():                      # у сменного отчёта «по» скрыт и равен «с»
                self.to_box.setCurrentIndex(self.from_box.currentIndex())
            own = self._own_id()
            chosen = {self.from_box.currentData(), self.to_box.currentData()}
            if chosen != {own} and not self.require_past():
                self._select(own, own)              # отказ записан в журнал пользователей — своя смена
        finally:
            self._filling = False
        self.rebuild()

    # ---------- построение ----------

    def _set_ready(self, ready: bool) -> None:
        for b in (self.btn_print, self.btn_pdf, self.btn_excel):
            b.setEnabled(ready)

    def rebuild(self) -> None:
        """Перестроить показанный отчёт по отбору; ошибка построителя — в строке сообщения, предпросмотр пуст."""
        self._doc, self._html, self._period = None, "", None
        self.info_label.clear()
        first, last = self.from_box.currentData(), self.to_box.currentData()
        if first is None:
            self._clear_view()
            self._set_ready(False)
            return
        if self._single():
            last = first
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ctx = self.make_ctx()
            period = make_period(ctx.sj, first, last, ctx.now)
            doc = catalog.BY_KEY[self.key].build(ctx, period)
            html = to_html(doc)
        except Exception as e:  # noqa: BLE001 — любой сбой построителя показывается оператору
            self.info_label.setText(NOT_BUILT.format(text=e))
            self._clear_view()
            self._set_ready(False)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._doc, self._html, self._period = doc, html, period
        if doc.compact:
            self.sheet.set_html(html, is_wide(doc))
            self.view.setCurrentWidget(self.sheet)
        else:
            self.preview.setHtml(html)
            self.view.setCurrentWidget(self.preview)
        self._set_ready(True)

    def _clear_view(self) -> None:
        self.preview.clear()
        self.sheet.clear()
        self.view.setCurrentWidget(self.preview)

    def html(self) -> str:
        return self._html

    def period(self) -> Period | None:
        return self._period

    # ---------- печать и файлы ----------

    def print_report(self) -> None:
        if self._html:
            pdf_out.print_html(self._html, self, is_wide(self._doc))

    def _save(self, ext: str, filt: str, write: Callable[[Path], None]) -> None:
        if self._doc is None:
            return
        key, period, folder = self.key, self._period, self.folder()
        try:                                        # папка по умолчанию — до окна; ошибку покажет само сохранение
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        path = type(self).ask_save(self, folder / f"{self._doc.file_stem}{ext}", filt)
        if path is None:                            # отмена — ничего
            return
        try:
            write(Path(path))
        except OSError as e:
            self.info_label.setText(NOT_SAVED.format(text=e))
            return
        self.info_label.setText(SAVED.format(path=path))
        self.on_saved(key, period, Path(path))

    def save_pdf(self) -> None:
        html, wide = self._html, is_wide(self._doc) if self._doc else False
        self._save(".pdf", PDF_FILTER, lambda path: pdf_out.save_pdf(html, path, wide))

    def save_excel(self) -> None:
        doc = self._doc
        self._save(".xlsx", XLSX_FILTER, lambda path: save_xlsx(doc, path))
