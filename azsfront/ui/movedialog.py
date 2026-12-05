"""Окно «Перенос заказа на»: куда перенести удержанный заказ (ждёт «Пуск»). Кнопка на каждую ТРК; непригодная —
серая, под названием причина из Station.move_check. Если на ТРК несколько подходящих рукавов — второй шаг «Рукав».
Открывается без блокировки (open()); перенос — Station.move в рабочем потоке окна."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QDialog, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from ..controller import Nozzle, Station
from .theme import button_font, min_button, px, px_font

TITLE = "Перенос заказа на"
COLUMNS = 3


class MoveDialog(QDialog):
    stop_all_requested = Signal()           # Ctrl+F9: окно поверх рабочего места

    def __init__(self, parent: QWidget | None, station: Station, src: Nozzle):
        super().__init__(parent)
        self.station, self.src = station, src
        self.chosen: tuple[int, int | None] | None = None
        self.cands: dict[int, list[Nozzle]] = {}
        self.pump_buttons: dict[int, QPushButton] = {}
        self.nozzle_buttons: dict[int, QPushButton] = {}
        self.setWindowTitle(f"{TITLE} · с ТРК {src.pump}")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setFont(px_font(14))
        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SetMinimumSize)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        self.head = QLabel()
        self.head.setFont(px_font(20, bold=True))
        root.addWidget(self.head)
        self.pages = QStackedWidget()
        root.addWidget(self.pages)

        self.pump_page = QWidget()
        grid = QGridLayout(self.pump_page)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        pumps = [p for p in station.pumps() if p != src.pump]
        for i, pump in enumerate(pumps):
            reason, cands = station.move_check(src, pump)
            self.cands[pump] = cands
            b = QPushButton(f"ТРК {pump}\n{reason}" if reason else f"ТРК {pump}")
            b.setFont(button_font())
            b.setMinimumSize(px(150), 2 * min_button())
            b.setEnabled(not reason)
            if reason:
                b.setToolTip(reason)
            b.clicked.connect(lambda _=False, p=pump: self._pump_chosen(p))
            grid.addWidget(b, i // COLUMNS, i % COLUMNS)
            self.pump_buttons[pump] = b
        self.pages.addWidget(self.pump_page)

        self.nozzle_page = QWidget()
        self.nozzle_row = QHBoxLayout(self.nozzle_page)
        self.nozzle_row.setContentsMargins(0, 0, 0, 0)
        self.pages.addWidget(self.nozzle_page)

        bottom = QHBoxLayout()
        self.btn_cancel = QPushButton("Отмена · Esc")
        self.btn_cancel.setFont(button_font())
        self.btn_cancel.setMinimumHeight(min_button())
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        bottom.addStretch(1)
        root.addLayout(bottom)

        stop_all = QShortcut(QKeySequence(Qt.CTRL | Qt.Key_F9), self)
        stop_all.activated.connect(self.stop_all_requested)
        stop_all.activatedAmbiguously.connect(self.stop_all_requested)
        self._show_pumps()

    def _show_pumps(self) -> None:
        self.head.setText(f"{TITLE} · {self.src.fuel} с ТРК {self.src.pump}")
        self.pages.setCurrentWidget(self.pump_page)

    def _pump_chosen(self, pump: int) -> None:
        cands = self.cands.get(pump, [])
        if len(cands) > 1:
            self._show_nozzles(pump, cands)
        elif cands:
            self.chosen = (pump, None)
            self.accept()

    def _show_nozzles(self, pump: int, cands: list[Nozzle]) -> None:
        while self.nozzle_row.count():
            item = self.nozzle_row.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.nozzle_buttons.clear()
        for n in cands:
            b = QPushButton(f"пист. {n.number}")
            b.setFont(button_font())
            b.setMinimumSize(px(130), 2 * min_button())
            b.clicked.connect(lambda _=False, p=pump, num=n.number: self._nozzle_chosen(p, num))
            self.nozzle_row.addWidget(b)
            self.nozzle_buttons[n.number] = b
        self.nozzle_row.addStretch(1)
        self.head.setText(f"ТРК {pump} · Рукав")
        self.pages.setCurrentWidget(self.nozzle_page)

    def _nozzle_chosen(self, pump: int, number: int) -> None:
        self.chosen = (pump, number)
        self.accept()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key_Escape:
            self.reject()
