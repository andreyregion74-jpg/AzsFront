"""Окно «Аварийный сброс заказа»: отправленный заказ на посту без связи. Данных о наливе от колонки нет —
оператор смотрит последний заказ на дисплее ТРК и вводит налитое (литры или сумму, второе — по цене заказа).
Открывается без блокировки (open()); запись — Station.emergency_close в рабочем потоке окна."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QDialog, QGridLayout, QHBoxLayout, QLabel, QLayout, QMessageBox, QPushButton,
                               QVBoxLayout, QWidget)

from ..controller import Nozzle, Order
from ..protocols.common import PresetKind, money
from .orderdialog import KEYPAD, _btn, _Field, _grouped, _px, _red
from .postmodel import fmt_liters, fmt_money
from .theme import min_button, px, tok

TITLE = "Аварийный сброс заказа"
TEXT_NO_LINK = ("Связи с колонкой нет. Невозможно получить актуальные данные о наливе. "
                "Посмотрите последний заказ на дисплее ТРК.")
TEXT_EMPTY = "Введите налитое с дисплея ТРК или нажмите «Налива не было»"
TEXT_OVER = "Больше заказа — проверьте"
MAX_INT, MAX_FRAC = 6, 2
CENT = Decimal("0.01")


def ask_over(parent: QWidget, text: str) -> bool:
    """Налито больше заказа — переспрос перед записью. Подменяется в тестах (EmergencyDialog.ask_over)."""
    box = QMessageBox(QMessageBox.Warning, TITLE, f"{text}\nНалито больше заказа. Записать?",
                      QMessageBox.Yes | QMessageBox.No, parent)
    box.button(QMessageBox.Yes).setText("Да")
    box.button(QMessageBox.No).setText("Нет")
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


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


def _parse(text: str) -> Decimal | None:
    if not text.strip(","):
        return None
    try:
        return Decimal(text.replace(",", ".").rstrip("."))
    except InvalidOperation:
        return None


class EmergencyDraft:
    """Ввод налитого без Qt: одно поле набирается, второе считается по цене заказа (HALF_UP, 2 знака)."""

    def __init__(self, order: Order, price: Decimal, prepaid: Decimal | None):
        self.order, self.price, self.prepaid = order, Decimal(price), prepaid
        self.active = "liters"          # куда пишут цифры: "liters" | "money"
        self.source = "liters"          # какое поле набрано (второе — расчётное)
        self.text = ""

    def type_key(self, ch: str) -> None:
        if self.active != self.source:  # набор во втором поле — теперь оно исходное
            self.source, self.text = self.active, ""
        new = _edit(self.text, ch)
        if new is not None:
            self.text = new

    def no_fill(self) -> None:
        self.active = self.source = "liters"
        self.text = "0"

    def volume(self) -> Decimal | None:
        v = _parse(self.text)
        if v is None:
            return None
        if self.source == "liters":
            return v.quantize(CENT, ROUND_HALF_UP)
        return (v / self.price).quantize(CENT, ROUND_HALF_UP) if self.price else Decimal(0)

    def amount(self) -> Decimal | None:
        v = _parse(self.text)
        if v is None:
            return None
        return money(v * self.price) if self.source == "liters" else money(v)

    def refund(self) -> Decimal | None:
        a = self.amount()
        if self.prepaid is None or a is None:
            return None
        return max(Decimal(0), self.prepaid - a)

    def over(self) -> bool:
        """Налито больше заказа: сумма больше предоплаты (или денежного заказа), литры больше заказанных."""
        v, a, o = self.volume(), self.amount(), self.order
        if v is None or a is None:
            return False
        if self.prepaid is not None and a > self.prepaid:
            return True
        if o.kind == PresetKind.VOLUME:
            return v > o.value
        if o.kind == PresetKind.MONEY:
            return a > o.value
        return False

    def error(self) -> str:
        return TEXT_EMPTY if self.volume() is None else ""


def _order_text(o: Order) -> str:
    if o.kind == PresetKind.MONEY:
        return f"{fmt_money(o.value)} ₽"
    if o.kind == PresetKind.VOLUME:
        return f"{fmt_liters(o.value)} л"
    return "полный бак"


class EmergencyDialog(QDialog):
    ask_over = staticmethod(ask_over)       # (parent, текст) -> bool
    stop_all_requested = Signal()           # Ctrl+F9: окно поверх рабочего места

    def __init__(self, parent: QWidget | None, nz: Nozzle, prepaid: Decimal | None):
        super().__init__(parent)
        self.nz = nz
        order = nz.order
        price = order.price or nz.price
        self.draft = EmergencyDraft(order, price, prepaid)
        self.setWindowTitle(f"{TITLE} ТРК {nz.pump}")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setFont(_px(14))
        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SetMinimumSize)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        head = QLabel(f"{TITLE} · ТРК {nz.pump}")
        head.setFont(_px(20, bold=True))
        root.addWidget(head)
        self.message = QLabel(TEXT_NO_LINK)
        self.message.setWordWrap(True)
        self.message.setFont(_px(16, bold=True))
        self.message.setStyleSheet(f"color: {_red()};")
        root.addWidget(self.message)

        info = QGridLayout()
        info.setHorizontalSpacing(16)
        info.setVerticalSpacing(2)
        rows = (("Топливо", f"{nz.fuel} · {fmt_money(price)} ₽/л"), ("Заказ", _order_text(order)),
                ("Основание", order.payment),
                ("Предоплата", f"{fmt_money(prepaid)} ₽" if prepaid is not None else "нет"))
        self.info: dict[str, QLabel] = {}
        for i, (cap, val) in enumerate(rows):
            c = QLabel(cap)
            c.setStyleSheet(f"color: {tok('text_muted')};")
            v = QLabel(val)
            v.setFont(_px(16, bold=True))
            info.addWidget(c, i, 0)
            info.addWidget(v, i, 1)
            self.info[cap] = v
        info.setColumnStretch(2, 1)
        root.addLayout(info)

        body = QHBoxLayout()
        body.setSpacing(20)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.field_liters = _Field(26, px(300), min_button() + 16)
        self.field_amount = _Field(26, px(300), min_button() + 16)
        for r, (cap, f, name) in enumerate((("Налито, л", self.field_liters, "liters"),
                                            ("Сумма, ₽", self.field_amount, "money"))):
            lb = QLabel(cap)
            lb.setFont(_px(16, bold=True))
            grid.addWidget(lb, r, 0)
            grid.addWidget(f, r, 1)
            f.clicked.connect(lambda n=name: self._activate(n))
        self.btn_none = _btn("Налива не было")
        self.btn_none.setFont(_px(16))
        self.btn_none.clicked.connect(self._no_fill)
        grid.addWidget(self.btn_none, 2, 1, Qt.AlignLeft)
        self.warn_label = QLabel(TEXT_OVER)
        self.warn_label.setFont(_px(16, bold=True))
        self.warn_label.setStyleSheet(f"background: {tok('yellow_msg')[0]}; color: {tok('yellow_msg')[1]}; "
                                      f"padding: 4px 8px;")
        grid.addWidget(self.warn_label, 3, 0, 1, 2)
        self.refund_label = QLabel()
        self.refund_label.setFont(_px(28, bold=True))
        self.refund_label.setStyleSheet(f"color: {tok('ink')};")
        grid.addWidget(self.refund_label, 4, 0, 1, 2)
        self.err_label = QLabel()
        self.err_label.setFont(_px(16, bold=True))
        self.err_label.setStyleSheet(f"color: {_red()};")
        self.err_label.setWordWrap(True)
        self.err_label.setMinimumHeight(px(24))
        grid.addWidget(self.err_label, 5, 0, 1, 2)
        grid.setRowStretch(6, 1)
        body.addLayout(grid, 1)

        pad = QGridLayout()
        pad.setSpacing(6)
        self.keypad: dict[str, QPushButton] = {}
        for i, k in enumerate(KEYPAD):
            b = _btn(k)
            b.setFont(_px(22, bold=True))
            b.setMinimumSize(px(72), px(56))
            b.clicked.connect(lambda _=False, k=k: self._type("\b" if k == "←" else k))
            pad.addWidget(b, i // 3, i % 3)
            self.keypad[k] = b
        pad.setRowStretch(4, 1)
        body.addLayout(pad)
        root.addLayout(body)

        bottom = QHBoxLayout()
        self.btn_cancel = _btn("Отмена · Esc")
        self.btn_ok = _btn("Записать и вернуть · Enter")
        self.btn_ok.setFont(_px(16, bold=True))
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self.try_accept)
        bottom.addWidget(self.btn_cancel)
        bottom.addStretch(1)
        hint = QLabel("Tab — литры / сумма")
        hint.setFont(_px(13))
        hint.setStyleSheet(f"color: {tok('text_muted')};")
        bottom.addWidget(hint)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_ok)
        root.addLayout(bottom)

        stop_all = QShortcut(QKeySequence(Qt.CTRL | Qt.Key_F9), self)
        stop_all.activated.connect(self.stop_all_requested)
        stop_all.activatedAmbiguously.connect(self.stop_all_requested)
        self._render()

    # ---------- результат ----------

    @property
    def volume(self) -> Decimal | None:
        return self.draft.volume()

    @property
    def amount(self) -> Decimal | None:
        return self.draft.amount()

    # ---------- отрисовка ----------

    def _shown(self, field: str) -> str:
        d = self.draft
        if d.source == field:
            return _grouped(d.text) if d.text else ""
        v = d.volume() if field == "liters" else d.amount()
        return "" if v is None else (fmt_liters(v) if field == "liters" else fmt_money(v))

    def _render(self) -> None:
        d = self.draft
        self.field_liters.setText(self._shown("liters"))
        self.field_amount.setText(self._shown("money"))
        self.field_liters.set_active(d.active == "liters")
        self.field_amount.set_active(d.active == "money")
        self.warn_label.setVisible(d.over())
        r = d.refund()
        if d.prepaid is None:
            self.refund_label.hide()
        else:
            self.refund_label.show()
            self.refund_label.setText(f"Вернуть клиенту: {fmt_money(r if r is not None else d.prepaid)} ₽")

    def _changed(self) -> None:
        self.err_label.setText("")
        self._render()

    def _type(self, ch: str) -> None:
        self.draft.type_key(ch)
        self._changed()

    def _activate(self, field: str) -> None:
        self.draft.active = field
        self._render()

    def _no_fill(self) -> None:
        self.draft.no_fill()
        self._changed()

    def try_accept(self) -> None:
        d = self.draft
        err = d.error()
        if err:
            self.err_label.setText(err)
            return
        if d.over() and not type(self).ask_over(
                self, f"ТРК {self.nz.pump}: {fmt_liters(d.volume())} л на {fmt_money(d.amount())} ₽"):
            return
        self.accept()

    def event(self, e) -> bool:  # noqa: D401
        if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self._activate("money" if self.draft.active == "liters" else "liters")
            return True
        return super().event(e)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        key, txt = e.key(), e.text()
        if key == Qt.Key_Escape:
            self.reject()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.try_accept()
        elif key == Qt.Key_Backspace:
            self._type("\b")
        elif txt and txt in "0123456789,.":
            self._type(txt)
