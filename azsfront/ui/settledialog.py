"""Окно «Расчёт»: оплата налива постоплаты. Показывает ТРК, топливо, литры, сумму; основание можно сменить
(картой вместо наличных); для наличных — «Принято» и «Сдача». «Оплатить» недоступна, пока принято меньше суммы.
Открывается без блокировки (open()); запись оплаты — Journal.settle (ровно один раз) в рабочем месте."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout, QWidget

from ..bases import Basis
from ..protocols.common import money
from .orderdialog import KEYPAD, _btn, _Field, _grouped, _px, _red
from .postmodel import fmt_liters, fmt_money
from .theme import px, tok

TITLE = "Расчёт"
MAX_INT, MAX_FRAC = 7, 2


def _edit(text: str, ch: str) -> str | None:
    if ch == "\b":
        return text[:-1]
    if ch in ",.":
        return None if "," in text else (text or "0") + ","
    if len(ch) == 1 and ch.isdigit():
        whole, sep, frac = text.partition(",")
        if (sep and len(frac) >= MAX_FRAC) or (not sep and len(whole) >= MAX_INT and whole != "0"):
            return None
        return ("" if text == "0" else text) + ch
    return None


class SettleDialog(QDialog):
    stop_all_requested = Signal()           # Ctrl+F9: окно поверх рабочего места

    def __init__(self, parent: QWidget | None, row: dict, bases: list[Basis], ws: dict):
        super().__init__(parent)
        self.row = row
        self.amount = money(Decimal(str(row["amount"])))
        self.bases = [b for b in bases if not b.tech]
        self.basis: Basis = (next((b for b in self.bases if b.name == row.get("payment")), None)
                             or next((b for b in self.bases if b.default), None) or self.bases[0])
        self.accepted_text = ""
        self.setWindowTitle(f"{TITLE} · ТРК {row['pump']}")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setFont(_px(14))
        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SetMinimumSize)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        self.head = QLabel(f"ТРК {row['pump']} · {row['fuel']}")
        self.head.setFont(_px(20, bold=True))
        root.addWidget(self.head)
        self.info = QLabel(f"{fmt_liters(Decimal(str(row['volume'])))} л · к оплате {fmt_money(self.amount)} ₽")
        self.info.setFont(_px(24, bold=True))
        root.addWidget(self.info)

        base_row = QHBoxLayout()
        cap = QLabel("Основание")
        cap.setFont(_px(16))
        base_row.addWidget(cap)
        self.basis_buttons: dict[str, QPushButton] = {}
        for b in self.bases:
            btn = _btn(b.name, True)
            btn.clicked.connect(lambda _=False, b=b: self._pick(b))
            base_row.addWidget(btn)
            self.basis_buttons[b.name] = btn
        base_row.addStretch(1)
        root.addLayout(base_row)

        body = QHBoxLayout()
        body.setSpacing(20)
        self.cash_box = QWidget()
        grid = QGridLayout(self.cash_box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.accepted_caption = QLabel("Принято")
        self.accepted_caption.setFont(_px(16, bold=True))
        grid.addWidget(self.accepted_caption, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.field_accepted = _Field(24, px(300), px(52))
        grid.addWidget(self.field_accepted, 0, 1)
        acc_row = QHBoxLayout()
        acc_row.setSpacing(6)
        self.btn_no_change = _btn("Без сдачи")
        self.btn_no_change.clicked.connect(self._no_change)
        acc_row.addWidget(self.btn_no_change)
        self.accepted_buttons: list[QPushButton] = []
        for v in ws["quick_accepted"]:
            b = _btn(_grouped(str(int(v))))
            b.clicked.connect(lambda _=False, v=v: self._set_accepted(str(int(v))))
            acc_row.addWidget(b)
            self.accepted_buttons.append(b)
        acc_row.addStretch(1)
        grid.addLayout(acc_row, 1, 1)
        self.change_label = QLabel()
        self.change_label.setFont(_px(24, bold=True))
        self.change_label.setMinimumHeight(px(34))
        grid.addWidget(self.change_label, 2, 1)
        grid.setRowStretch(3, 1)
        body.addWidget(self.cash_box, 1)

        pad = QGridLayout()
        pad.setSpacing(6)
        self.keypad: dict[str, QPushButton] = {}
        for i, k in enumerate(KEYPAD):
            b = _btn(k)
            b.setFont(_px(22, bold=True))
            b.setMinimumSize(px(72), px(56))
            b.clicked.connect(lambda _=False, k=k: self.type_key("\b" if k == "←" else k))
            pad.addWidget(b, i // 3, i % 3)
            self.keypad[k] = b
        self.pad_box = QWidget()
        self.pad_box.setLayout(pad)
        body.addWidget(self.pad_box)
        root.addLayout(body)

        bottom = QHBoxLayout()
        self.btn_close = _btn("Закрыть")
        self.btn_close.clicked.connect(self.reject)
        self.btn_pay = _btn("Оплатить")
        self.btn_pay.setFont(_px(16, bold=True))
        self.btn_pay.clicked.connect(self.try_accept)
        bottom.addWidget(self.btn_close)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_pay)
        root.addLayout(bottom)

        stop_all = QShortcut(QKeySequence(Qt.CTRL | Qt.Key_F9), self)
        stop_all.activated.connect(self.stop_all_requested)
        stop_all.activatedAmbiguously.connect(self.stop_all_requested)
        self._render()

    # ---------- состояние ----------

    @property
    def cash(self) -> bool:
        return self.basis.kind == "cash"

    @property
    def payment(self) -> str:
        return self.basis.name

    @property
    def accepted_cash(self) -> Decimal | None:
        """Принято наличными; для безнала — None. (Не `accepted`: так называется сигнал QDialog.)"""
        if not self.cash:
            return None
        return self.accepted_value()

    def accepted_value(self) -> Decimal | None:
        if not self.accepted_text.strip(","):
            return None
        return Decimal(self.accepted_text.replace(",", ".").rstrip(".")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)

    def can_pay(self) -> bool:
        if not self.cash:
            return True
        acc = self.accepted_value()
        return acc is not None and acc >= self.amount

    # ---------- действия ----------

    def _pick(self, basis: Basis) -> None:
        self.basis = basis
        self._render()

    def type_key(self, ch: str) -> None:
        if not self.cash:
            return
        new = _edit(self.accepted_text, ch)
        if new is not None:
            self.accepted_text = new
            self._render()

    def _set_accepted(self, text: str) -> None:
        self.accepted_text = text
        self._render()

    def _no_change(self) -> None:
        self._set_accepted(f"{self.amount:f}".rstrip("0").rstrip(".").replace(".", ","))

    def try_accept(self) -> None:
        if self.can_pay():
            self.accept()

    # ---------- отрисовка ----------

    def _render(self) -> None:
        for name, btn in self.basis_buttons.items():
            btn.setChecked(name == self.basis.name)
        self.cash_box.setVisible(self.cash)
        self.pad_box.setVisible(self.cash)
        self.field_accepted.set_active(True)
        self.field_accepted.setText(_grouped(self.accepted_text) if self.accepted_text else "")
        acc = self.accepted_value()
        if acc is None:
            text, color = "Укажите принятую сумму", _red()
        elif acc < self.amount:
            text, color = "Принято меньше суммы", _red()
        else:
            text, color = f"Сдача {fmt_money(money(acc - self.amount))} ₽", tok("ok_green")
        self.change_label.setText(text)
        self.change_label.setStyleSheet(f"color: {color};")
        self.btn_pay.setEnabled(self.can_pay())

    def keyPressEvent(self, e) -> None:  # noqa: N802
        key, txt = e.key(), e.text()
        if key == Qt.Key_Escape:
            self.reject()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.try_accept()
        elif key == Qt.Key_Backspace:
            self.type_key("\b")
        elif txt and txt in "0123456789,.":
            self.type_key(txt)
