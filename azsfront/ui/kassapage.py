"""Окно «Касса» (второе окно поверх рабочего места): состояние ККТ, смена, X/Z, внесение/выплата, чеки.

Команды идут в службу кассы (по одной в кассе); ответ приходит из её потока сигналом. Вопросы оператору —
через `ask_yes(текст) -> bool` и `ask_amount(текст) -> Decimal | None` (в тестах подменяются)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Callable

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ..kassa.fuel import FuelReceipts
from ..kassa.journal import CHOICE, ERROR, NO_RECEIPT, PENDING, PRINTED
from ..kassa.service import KassaService
from . import theme
from .postmodel import fmt_money

NO_KASSA = "Касса не подключена (Параметры системы → Устройства → Касса)"
BLOCKED_Z = "Есть ненапечатанные чеки — напечатайте или закройте без чека"
ASK_Z = "Закрыть смену на кассе и снять Z-отчёт?"
ASK_SKIP = "Закрыть чек без печати? Продажа останется без чека."
STATES = {CHOICE: "ждёт выбора", PENDING: "печатается", PRINTED: "напечатан", ERROR: "не напечатан",
          NO_RECEIPT: "без чека"}
DONE_TEXT = {"open_shift": "Смена открыта", "close_shift": "Z-отчёт снят", "report_x": "X-отчёт напечатан",
             "cash_in": "Внесение проведено", "cash_out": "Выплата проведена"}


def _when(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError):
        return str(iso or "")


class KassaPage(QWidget):
    COLS = ["Время", "ТРК", "Основание", "Сумма", "Состояние", "ФД", "Ошибка"]
    finished = Signal(str, object, object)      # (команда, результат, ошибка) из потока службы

    def __init__(self, service: KassaService | None, receipts: FuelReceipts | None, cashier: str,
                 cashier_inn: str, ask_yes: Callable[[str], bool],
                 ask_amount: Callable[[str], Decimal | None]):
        super().__init__()
        self.service, self.receipts = service, receipts
        self.cashier, self.cashier_inn = cashier, cashier_inn
        self.ask_yes, self.ask_amount = ask_yes, ask_amount
        self._ids: list[int] = []
        lay = QVBoxLayout(self)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.btn_refresh = QPushButton("Обновить")
        top = QHBoxLayout()
        top.addWidget(self.status_label, 1)
        top.addWidget(self.btn_refresh)
        lay.addLayout(top)
        self.btn_open = QPushButton("Открыть смену")
        self.btn_x = QPushButton("X-отчёт")
        self.btn_z = QPushButton("Z-отчёт")
        self.btn_in = QPushButton("Внесение")
        self.btn_out = QPushButton("Выплата")
        self.commands = [self.btn_open, self.btn_x, self.btn_z, self.btn_in, self.btn_out]
        row = QHBoxLayout()
        for b in self.commands:
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.busy_label = QLabel()
        self.info_label = QLabel()
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {theme.tok('red_msg')[0]};")
        for lb in (self.busy_label, self.info_label, self.error_label):
            lay.addWidget(lb)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        lay.addWidget(self.table, 1)
        self.btn_retry = QPushButton("Повторить")
        self.btn_skip = QPushButton("Закрыть без чека")
        rrow = QHBoxLayout()
        rrow.addWidget(self.btn_retry)
        rrow.addWidget(self.btn_skip)
        rrow.addStretch(1)
        lay.addLayout(rrow)

        self.finished.connect(self._finished)
        self.btn_refresh.clicked.connect(self._refresh)
        self.btn_open.clicked.connect(lambda: self._run("open_shift", lambda k: k.open_shift(*self._who())))
        self.btn_x.clicked.connect(lambda: self._run("report_x", lambda k: k.report_x(*self._who())))
        self.btn_z.clicked.connect(self._z)
        self.btn_in.clicked.connect(lambda: self._cash("cash_in", "Внесение в кассу, ₽"))
        self.btn_out.clicked.connect(lambda: self._cash("cash_out", "Выплата из кассы, ₽"))
        self.btn_retry.clicked.connect(self._retry)
        self.btn_skip.clicked.connect(self._skip)
        self.table.itemSelectionChanged.connect(self._row_buttons)
        self.timer = QTimer(self)                   # служба работает в своём потоке — вид догоняет её сам
        self.timer.timeout.connect(self.update_view)
        if service is not None:
            service.refresh()
        self.update_view()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if self.service is not None:
            self.timer.start(300)

    def hideEvent(self, e) -> None:  # noqa: N802
        self.timer.stop()                           # закрытое окно не опрашивает службу и журнал
        super().hideEvent(e)

    # ---------- команды ----------

    def _who(self) -> tuple[str, str]:
        return self.cashier, self.cashier_inn

    def _run(self, name: str, fn) -> None:
        self.error_label.clear()
        self.info_label.clear()
        self.service.submit(name, fn, done=lambda res, err: self.finished.emit(name, res, err))
        self.update_view()

    def _finished(self, name: str, _res, err) -> None:
        if err is not None:
            self.error_label.setText(err.text)
        else:
            self.info_label.setText(DONE_TEXT.get(name, ""))
        self.service.refresh()
        self.update_view()

    def _refresh(self) -> None:
        self.service.refresh()
        self.update_view()

    def _z(self) -> None:
        if self.receipts is not None and self.receipts.blocks_z():
            self.error_label.setText(BLOCKED_Z)
            return
        if self.ask_yes(ASK_Z):
            self._run("close_shift", lambda k: k.close_shift(*self._who()))

    def _cash(self, name: str, question: str) -> None:
        amount = self.ask_amount(question)
        if amount is None:
            return
        method = name
        self._run(name, lambda k: getattr(k, method)(Decimal(amount), *self._who()))

    # ---------- чеки ----------

    def selected(self) -> dict | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows or self.receipts is None:
            return None
        return self.receipts.journal.get(self._ids[rows[0].row()])

    def select(self, rid: int) -> None:
        self.table.selectRow(self._ids.index(rid))

    def row_ids(self) -> list[int]:
        return list(self._ids)

    def _row_buttons(self) -> None:
        r = self.selected()
        state = r["state"] if r else None
        choice = state == CHOICE
        self.btn_retry.setText("Чек" if choice else "Повторить")
        self.btn_skip.setText("Без чека" if choice else "Закрыть без чека")
        self.btn_retry.setEnabled(state in (CHOICE, ERROR))
        self.btn_skip.setEnabled(state in (CHOICE, ERROR))

    def _retry(self) -> None:
        r = self.selected()
        if r is not None and r["state"] in (CHOICE, ERROR):
            self.receipts.print_receipt(r["id"])
            self.update_view()

    def _skip(self) -> None:
        r = self.selected()
        if r is None or r["state"] not in (CHOICE, ERROR):
            return
        if r["state"] == ERROR and not self.ask_yes(ASK_SKIP):
            return
        self.receipts.no_receipt(r["id"])
        self.update_view()

    # ---------- вид ----------

    def _status_text(self) -> str:
        st = self.service.last_status
        if st is None:
            return "Связь: проверяется…"
        if not st.online:
            return "Связь: нет — касса не отвечает"
        parts = [f"Связь: есть · {st.model}"]
        if st.shift_open:
            parts.append(f"Смена № {st.shift_no} открыта {_when(st.shift_opened_at)} (чеков: {st.receipts_in_shift})")
        else:
            parts.append("Смена закрыта")
        parts.append(f"Наличных в кассе: {fmt_money(st.cash)} ₽")
        return "\n".join(parts)

    def _rows(self) -> list[dict]:
        st = self.service.last_status
        since = st.shift_opened_at if st is not None and st.shift_open and st.shift_opened_at else \
            datetime.now().strftime("%Y-%m-%dT00:00:00")
        unfinished = self.receipts.unprinted()
        ids = {r["id"] for r in unfinished}
        rest = [r for r in reversed(self.receipts.journal.since(since)) if r["id"] not in ids]
        return unfinished + rest

    def update_view(self) -> None:
        if self.service is None:
            self.status_label.setText(NO_KASSA)
            for b in (*self.commands, self.btn_refresh, self.btn_retry, self.btn_skip):
                b.hide()
            self.table.hide()
            self.timer.stop()
            return
        busy = self.service.busy
        self.status_label.setText(self._status_text())
        self.busy_label.setText("Касса работает…" if busy else "")
        for b in self.commands:
            b.setEnabled(not busy)
        if self.receipts is None:
            return
        keep = self.selected()
        rows = self._rows()
        self._ids = [r["id"] for r in rows]
        self.table.setRowCount(len(rows))
        red = QColor(theme.tok("red_msg")[0])
        for i, r in enumerate(rows):
            vals = [str(r["created"] or "").replace("T", " "), r["pump"] if r["pump"] is not None else "",
                    r["payment"], fmt_money(Decimal(r["amount"] or 0)), STATES.get(r["state"], r["state"]),
                    r["fd"] or "", r["error_text"] or ""]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(str(v))
                if r["state"] in (ERROR, CHOICE):
                    item.setForeground(red)
                self.table.setItem(i, c, item)
        if keep is not None and keep["id"] in self._ids:
            self.table.selectRow(self._ids.index(keep["id"]))
        self._row_buttons()
