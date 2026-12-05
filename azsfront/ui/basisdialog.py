"""Окно «Основание»: вертикальный список оснований оплаты. Первый шаг заказа ГСМ."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..bases import Basis
from .orderdialog import CLICK_GUARD_S
from .theme import bold_buttons, min_button, px_font


class BasisDialog(QDialog):
    stop_all_requested = Signal()            # Ctrl+F9: окно модальное — ярлык рабочего места сюда не доходит

    def __init__(self, parent: QWidget | None, pump: int, bases: list[Basis], default: Basis):
        super().__init__(parent)
        self.setWindowTitle("Основание")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.pump, self.bases = pump, list(bases)
        self.chosen: Basis = default
        self._picked = False
        self._opened_at = time.monotonic()
        self.setFont(px_font(14))
        lay = QVBoxLayout(self)
        self.head = QLabel(f"ТРК {pump} · выберите основание")
        lay.addWidget(self.head)
        self.buttons: dict[str, QPushButton] = {}
        for i, b in enumerate(self.bases, 1):
            btn = QPushButton(f"{i}  {b.name}" if i <= 9 else b.name)
            btn.setMinimumHeight(min_button())
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.NoFocus)       # клавиши всегда приходят окну
            btn.clicked.connect(lambda _=False, b=b: self._pick(b))
            lay.addWidget(btn)
            self.buttons[b.name] = btn
        row = QHBoxLayout()
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setMinimumHeight(min_button())
        self.btn_cancel.setFocusPolicy(Qt.NoFocus)
        row.addWidget(self.btn_cancel)
        self.btn_cancel.clicked.connect(self.reject)
        lay.addLayout(row)
        lay.addWidget(QLabel("Щелчок — выбрать · ↑ ↓ + Enter · 1–9 — сразу · Esc — отмена"))
        self.setMinimumWidth(round(420 * px_font(14).pixelSize() / 14))
        stop_all = QShortcut(QKeySequence(Qt.CTRL | Qt.Key_F9), self)
        stop_all.activated.connect(self.stop_all_requested)
        stop_all.activatedAmbiguously.connect(self.stop_all_requested)
        bold_buttons(self)
        self._select(default)

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._opened_at = time.monotonic()

    def _pick(self, basis: Basis) -> None:
        """Щелчок по основанию: выбрать и сразу открыть ввод; повторный щелчок (двойной) игнорируется."""
        if self._picked or time.monotonic() - self._opened_at < CLICK_GUARD_S:
            return                                  # хвост щелчка, открывшего окно, ничего не выбирает
        self._picked = True
        self._select(basis)
        self.accept()

    def _select(self, basis: Basis) -> None:
        self.chosen = basis
        for name, btn in self.buttons.items():
            btn.setChecked(name == basis.name)

    def _step(self, d: int) -> None:
        i = self.bases.index(self.chosen) + d
        self._select(self.bases[max(0, min(len(self.bases) - 1, i))])

    def keyPressEvent(self, e) -> None:  # noqa: N802
        key = e.key()
        if key == Qt.Key_Escape:
            self.reject()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.accept()
        elif key in (Qt.Key_Up, Qt.Key_Left):
            self._step(-1)
        elif key in (Qt.Key_Down, Qt.Key_Right):
            self._step(1)
        elif Qt.Key_1 <= key <= Qt.Key_9 and not e.modifiers() & Qt.ControlModifier:
            n = key - Qt.Key_1
            if n < len(self.bases):
                self._select(self.bases[n])
                self.accept()
        else:
            e.ignore()
