"""Окно «Проверка купюроприёмника»: пробный приём, последние купюры, спорные купюры, счётчик кассеты.

Сеанс отсюда — `purpose = "test"`: купюры настоящие и остаются в кассете, но в выручку не идут."""

from __future__ import annotations

from decimal import Decimal

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..cashin.journal import CREDITED, DISMISSED, DISPUTED, RETURNED, STACKING
from ..cashin.model import AcceptorError
from ..cashin.service import CashInService
from . import theme

STATES = {STACKING: "укладывается", CREDITED: "зачтена", RETURNED: "возвращена", DISPUTED: "СПОРНАЯ",
          DISMISSED: "не зачислена"}
COLUMNS = ["№", "Время", "Купюра", "Состояние", "Причина", "Решил"]


class _Bridge(QObject):
    event = Signal(str, object)


class CashinCheck(QDialog):
    def __init__(self, service: CashInService, who: str, parent=None):
        super().__init__(parent)
        self.service, self.who = service, who
        self.setWindowTitle("Проверка купюроприёмника")
        self.resize(theme.px(860), theme.px(600))
        self.setFont(theme.base_font())
        self.setStyleSheet(theme.build_qss() + f"QTableWidget::item:selected {{ background: {theme.tok('tab_sel')}; "
                           f"color: {theme.tok('field_text')}; }}")     # в общей теме у ячеек нет фона выделения
        lay = QVBoxLayout(self)
        self.state_label = QLabel()
        self.state_label.setWordWrap(True)
        lay.addWidget(self.state_label)
        self.sum_label = QLabel()
        self.sum_label.setFont(theme.px_font(28))
        self.sum_label.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.sum_label)
        self.event_label = QLabel("Купюры настоящие и останутся в кассете; в выручку проверка не идёт.")
        self.event_label.setAlignment(Qt.AlignCenter)
        self.event_label.setWordWrap(True)
        lay.addWidget(self.event_label)
        row = QHBoxLayout()
        self.start_button = QPushButton("Начать приём")
        self.finish_button = QPushButton("Закончить")
        row.addWidget(self.start_button)
        row.addWidget(self.finish_button)
        self.emul_box = QComboBox()
        self.emul_button = QPushButton("Вставить (эмулятор)")
        if service.emulator is not None:
            self.emul_box.addItems([str(v) for v in service.emulator.types.values()])
            self.emul_box.setCurrentText("500")
            row.addWidget(self.emul_box)
            row.addWidget(self.emul_button)
        row.addStretch(1)
        lay.addLayout(row)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.credit_button = QPushButton("Зачесть")
        self.dismiss_button = QPushButton("Не зачислять")
        self.reset_button = QPushButton("Обнулить счётчик кассеты")
        self.close_button = QPushButton("Закрыть")
        for b in (self.credit_button, self.dismiss_button, self.reset_button):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.close_button)
        lay.addLayout(row)

        self.start_button.clicked.connect(self.start)
        self.finish_button.clicked.connect(self.finish)
        self.emul_button.clicked.connect(self.insert)
        self.credit_button.clicked.connect(lambda: self.resolve(True))
        self.dismiss_button.clicked.connect(lambda: self.resolve(False))
        self.reset_button.clicked.connect(self.reset_cassette)
        self.close_button.clicked.connect(self.reject)
        self.table.itemSelectionChanged.connect(self._buttons)
        self._mine = False                      # сеанс начат отсюда
        self._closing = False
        self._shown: list = []
        self._bridge = _Bridge(self)
        self._bridge.event.connect(self._finished)
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    # --- показ ---

    def refresh(self) -> None:
        st = self.service.status()
        name = " ".join(x for x in (st.model, f"№ {st.serial}" if st.serial else "") if x)
        nominals = ", ".join(str(d) for d in st.denominations)
        self.state_label.setText(
            ("ЭМУЛЯТОР — " if self.service.emulator is not None else "") + st.text + (f" · {name}" if name else "")
            + f" · в кассете {st.cassette} шт." + (f"\nНоминалы в приёмнике: {nominals}" if nominals else ""))
        self.sum_label.setText(f"Внесено {self.service.accepted} ₽")
        rows = [(b["id"], b["created"].replace("T", " "), f"{b['amount']} ₽" if b["amount"] else "неизвестна",
                 STATES.get(b["state"], b["state"]), b["reason"] or "", b["decided_by"] or "")
                for b in reversed(self.service.journal.bills(50))]
        if rows != self._shown:
            keep = self.selected()
            self._shown = rows
            self.table.setRowCount(len(rows))
            for r, cells in enumerate(rows):
                for c, text in enumerate(cells):
                    self.table.setItem(r, c, QTableWidgetItem(str(text)))
                if cells[0] == keep:
                    self.table.selectRow(r)
        self._buttons()

    def selected(self) -> int | None:
        r = self.table.currentRow()
        return self._shown[r][0] if 0 <= r < len(self._shown) and self.table.selectedItems() else None

    def _buttons(self) -> None:
        self.start_button.setEnabled(self.service.ready and not self.service.busy)
        self.finish_button.setEnabled(self._mine and not self._closing)
        r = self.table.currentRow()
        disputed = self.selected() is not None and self._shown[r][3] == STATES[DISPUTED]
        self.credit_button.setEnabled(disputed)
        self.dismiss_button.setEnabled(disputed)

    # --- действия ---

    def start(self) -> None:
        try:
            self.service.start_session(purpose="test")
        except AcceptorError as e:
            self.event_label.setText(f"Приём не начат: {e.text}")
            return
        self._mine = True
        self.event_label.setText("Вставляйте купюры")
        self.refresh()

    def finish(self) -> None:
        if self._mine:
            self.event_label.setText("Заканчиваем приём…")
            self.service.finish_session(lambda total, err: self._bridge.event.emit("finished", (total, err)))

    def _finished(self, _kind: str, data) -> None:
        total, err = data
        self._mine = False
        self.event_label.setText(f"Приём закончен, внесено {total if total is not None else Decimal(0)} ₽"
                                 + (f". Ошибка: {err.text}" if err else ""))
        if self._closing:
            self.reject()
        else:
            self.refresh()

    def insert(self) -> None:
        if not self.service.emulator.insert(int(self.emul_box.currentText())):
            self.event_label.setText("Эмулятор сейчас не берёт купюры")

    def ask(self, text: str) -> bool:
        """Подтверждение (в тестах подменяется)."""
        return QMessageBox.question(self, self.windowTitle(), text) == QMessageBox.Yes

    def resolve(self, credit: bool) -> None:
        bid = self.selected()
        if bid is None:
            return
        bill = self._shown[self.table.currentRow()][2]
        text = (f"Купюра {bill} найдена в кассете. Зачесть её?" if credit
                else f"Купюры {bill} в кассете нет. Не зачислять её?")
        if self.ask(text + " Решение изменить нельзя."):
            self.service.resolve(bid, credit, self.who)
            self.refresh()

    def reset_cassette(self) -> None:
        n = self.service.status().cassette
        if self.ask(f"Купюры из кассеты вынуты? Счётчик ({n} шт.) станет нулевым."):
            self.service.reset_cassette(self.who)
            self.refresh()

    def reject(self) -> None:
        """Закрыть можно только после конца приёма: последняя купюра ещё может ехать."""
        if self._mine:
            if not self._closing:
                self._closing = True
                self.finish()
                self.refresh()
            return
        self.timer.stop()
        super().reject()
