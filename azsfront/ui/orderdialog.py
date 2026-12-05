"""Окно ввода заказа ГСМ (раздел 13 спецификации): шапка, топливо, ₽ / литры слева от крупного поля, пересчёт,
быстрые суммы, «Принято» и «Сдача» для наличных, экранная цифровая клавиатура. Клавиатура важнее мыши."""

from __future__ import annotations

import time

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QDialog, QGridLayout, QHBoxLayout, QLabel, QLayout, QMessageBox, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from ..bases import Basis
from ..controller import Nozzle
from ..protocols.common import State
from .orderlogic import OrderDraft, Unit
from .postmodel import fmt_money
from .theme import button_font, min_button, mono_font, px, px_font, tok

CLICK_GUARD_S = 0.3                    # мышь сразу после открытия окна не действует
POSTPAY_WARNING = "При неоплате платит оператор. Лучше — «Полный бак» с залогом"
KEYPAD = ("7", "8", "9", "4", "5", "6", "1", "2", "3", "0", ",", "←")


def _field_style(on: bool) -> str:
    """Поле, в которое пишут цифры, — в толстой рамке; неактивное — тонкая с полем, окно не прыгает."""
    border = f"border: 3px solid {tok('ink')};" if on else f"border: 1px solid {tok('border')}; margin: 2px;"
    return f"QLabel {{ background: {tok('field_bg')}; color: {tok('field_text')}; padding: 0 10px; {border} }}"


def _red() -> str:
    return tok("red_text")


def _green() -> str:
    return tok("ok_green")


def ask_liters(parent: QWidget, liters: str) -> bool:
    """Переспрос больших литров. Подменяется в тестах (OrderDialog.ask_confirm)."""
    box = QMessageBox(QMessageBox.Question, "Подтверждение", f"Точно {liters} литров?",
                      QMessageBox.Yes | QMessageBox.No, parent)
    box.button(QMessageBox.Yes).setText("Да")
    box.button(QMessageBox.No).setText("Нет")
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


def _btn(text: str, checkable: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setFont(button_font())
    b.setMinimumHeight(min_button())
    b.setCheckable(checkable)
    b.setFocusPolicy(Qt.NoFocus)             # клавиши всегда приходят окну
    return b


def _px(points: int, bold: bool = False):
    return px_font(points, bold)


def _grouped(text: str) -> str:
    """Набранный текст с пробелом в тысячах: «1000,5» -> «1 000,5»."""
    whole, sep, frac = text.partition(",")
    return f"{int(whole or 0):,}".replace(",", " ") + (sep + frac if sep else "")


class _Field(QLabel):
    """Крупное поле ввода: клик делает его активным."""
    clicked = Signal()

    def __init__(self, points: int, min_width: int, min_height: int):
        super().__init__()
        self.setFont(mono_font(points))
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setMinimumSize(min_width, min_height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setProperty("active", False)

    def set_active(self, on: bool) -> None:
        self.setProperty("active", on)
        self.setStyleSheet(_field_style(on))

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self.clicked.emit()
        e.accept()


class OrderDialog(QDialog):
    ask_confirm = staticmethod(ask_liters)   # (parent, "N") -> bool
    stop_all_requested = Signal()            # Ctrl+F9: окно модальное — ярлык рабочего места сюда не доходит
    back_requested = Signal()                # «← Основание»: вернуться к выбору основания

    def __init__(self, parent: QWidget | None, nozzles: list[Nozzle], basis: Basis, ws: dict,
                 unit: Unit | None = None, full_tank: bool = False,
                 preset_text: str | None = None, preselected_fuel: str | None = None, discounts=()):
        super().__init__(parent)
        self._opened_at = 0.0
        self.setWindowTitle("Заказ ГСМ")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setFont(px_font(14))
        self.nozzles, self.ws = nozzles, ws
        fuels: list = []
        for n in nozzles:
            if all(n.fuel != f for f, _ in fuels):
                fuels.append((n.fuel, n.price))
        lifted = next((n.fuel for n in nozzles if n.status.state == State.CALLING), None)
        line = getattr(nozzles[0], "line", None) if nozzles else None
        self.draft = OrderDraft(fuels, ws, basis, unit, preselected_fuel=lifted or preselected_fuel, discounts=discounts,
                                price_decimals=getattr(getattr(line, "driver", None), "price_decimals", None))
        if preset_text:
            self.draft.text = preset_text
        self.fuel_locked = lifted is not None
        d = self.draft

        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SetMinimumSize)        # окно не меньше содержимого — ничего не обрезано
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # --- шапка ---
        top = QHBoxLayout()
        pump = nozzles[0].pump if nozzles else 0
        self.head = QLabel(f"ТРК {pump} · {basis.name}")
        self.head.setFont(_px(20, bold=True))
        self.nozzle_label = QLabel(f"снят пистолет {lifted}" if lifted else "пистолет не снят")
        self.nozzle_label.setFont(_px(16, bold=lifted is not None))
        top.addWidget(self.head)
        top.addStretch(1)
        top.addWidget(self.nozzle_label)
        root.addLayout(top)

        # --- топливо ---
        self.fuel_buttons: dict[str, QPushButton] = {}
        if len(fuels) > 1 and not self.fuel_locked:
            row = QHBoxLayout()
            cap = QLabel("Топливо")
            cap.setFont(_px(16))
            row.addWidget(cap)
            for name, price in fuels:
                btn = _btn(f"{name} · {fmt_money(price)}", True)
                btn.setFont(_px(16))
                btn.clicked.connect(lambda _=False, n=name: self._pick_fuel(n))
                row.addWidget(btn)
                self.fuel_buttons[name] = btn
            row.addStretch(1)
            root.addLayout(row)

        # --- поля слева, клавиатура справа ---
        body = QHBoxLayout()
        body.setSpacing(20)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        unit_col = QVBoxLayout()
        unit_col.setSpacing(6)
        self.btn_rub = _btn("₽", True)
        self.btn_lit = _btn("Литры", True)
        for b, u in ((self.btn_rub, Unit.MONEY), (self.btn_lit, Unit.LITERS)):
            b.setFont(_px(16, bold=True))
            b.clicked.connect(lambda _=False, u=u: self._set_unit(u))
            unit_col.addWidget(b)
        grid.addLayout(unit_col, 0, 0)
        self.field_order = _Field(30, px(340), 2 * min_button() + 6)
        self.field_order.clicked.connect(lambda: self._activate("order"))
        grid.addWidget(self.field_order, 0, 1)

        self.sum_label = QLabel()
        self.sum_label.setFont(_px(16))
        self.sum_label.setMinimumHeight(px(22))
        self.discount_label = QLabel()                      # «Скидка: … — 54,20 ₽/л вместо 56,00»; нет скидки — скрыта
        self.discount_label.setFont(_px(14))
        self.discount_label.setStyleSheet(f"color: {_green()};")
        self.discount_label.hide()
        sum_box = QVBoxLayout()
        sum_box.setContentsMargins(0, 0, 0, 0)
        sum_box.setSpacing(0)
        sum_box.addWidget(self.sum_label)
        sum_box.addWidget(self.discount_label)
        grid.addLayout(sum_box, 1, 1)

        quick = QHBoxLayout()
        quick.setSpacing(6)
        n_quick = max(len(ws["quick_money"]), len(ws["quick_liters"]))
        self.quick_buttons: list[QPushButton] = []
        for i in range(n_quick):
            b = _btn("")
            b.clicked.connect(lambda _=False, i=i: self._quick(i))
            quick.addWidget(b)
            self.quick_buttons.append(b)
        self.btn_full = _btn("Полный бак", True)
        self.btn_full.clicked.connect(self.preset_full_tank)
        quick.addWidget(self.btn_full)
        self.btn_postpay = _btn("Постоплата", True)
        self.btn_postpay.setVisible(basis.postpay)
        self.btn_postpay.clicked.connect(self._toggle_postpay)
        quick.addWidget(self.btn_postpay)
        quick.addStretch(1)
        grid.addLayout(quick, 2, 1)

        self.accepted_caption = QLabel("Принято")
        self.accepted_caption.setFont(_px(16, bold=True))
        grid.addWidget(self.accepted_caption, 3, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.field_accepted = _Field(24, px(340), px(52))
        self.field_accepted.clicked.connect(lambda: self._activate("accepted"))
        grid.addWidget(self.field_accepted, 3, 1)

        self.acc_row = QWidget()
        acc = QHBoxLayout(self.acc_row)
        acc.setContentsMargins(0, 0, 0, 0)
        acc.setSpacing(6)
        self.btn_no_change = _btn("Без сдачи")
        self.btn_no_change.clicked.connect(self._no_change)
        acc.addWidget(self.btn_no_change)
        self.accepted_buttons: list[QPushButton] = []
        for v in d.quick_accepted():
            b = _btn(_grouped(str(int(v))))
            b.clicked.connect(lambda _=False, v=v: self._accepted_quick(v))
            acc.addWidget(b)
            self.accepted_buttons.append(b)
        acc.addStretch(1)
        grid.addWidget(self.acc_row, 4, 1)

        self.change_label = QLabel()
        self.change_label.setFont(_px(24, bold=True))
        self.change_label.setMinimumHeight(px(34))
        grid.addWidget(self.change_label, 5, 1)

        bg, fg = tok("yellow_msg")
        self.postpay_warning = QLabel(POSTPAY_WARNING)
        self.postpay_warning.setFont(_px(16, bold=True))
        self.postpay_warning.setWordWrap(True)
        self.postpay_warning.setStyleSheet(f"background: {bg}; color: {fg}; padding: 6px 10px;")
        self.postpay_warning.hide()
        grid.addWidget(self.postpay_warning, 5, 0, 1, 2)

        self.err_label = QLabel()
        self.err_label.setFont(_px(16, bold=True))
        self.err_label.setStyleSheet(f"color: {_red()};")
        self.err_label.setMinimumHeight(px(24))
        grid.addWidget(self.err_label, 6, 0, 1, 2)
        grid.setRowStretch(7, 1)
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

        # --- низ ---
        bottom = QHBoxLayout()
        self.btn_cancel = _btn("Отмена · Esc")
        self.btn_back = _btn("← Основание")
        self.btn_ok = _btn("Оформить · Enter")
        self.btn_ok.setFont(_px(16, bold=True))
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_back.clicked.connect(self.back_requested)
        self.btn_ok.clicked.connect(self.try_accept)
        bottom.addWidget(self.btn_cancel)
        bottom.addWidget(self.btn_back)
        bottom.addStretch(1)
        self.hint = QLabel()
        self.hint.setFont(_px(13))
        self.hint.setStyleSheet(f"color: {tok('text_muted')};")
        bottom.addWidget(self.hint)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_ok)
        root.addLayout(bottom)

        stop_all = QShortcut(QKeySequence(Qt.CTRL | Qt.Key_F9), self)
        stop_all.activated.connect(self.stop_all_requested)
        stop_all.activatedAmbiguously.connect(self.stop_all_requested)
        if full_tank:
            d.set_full_tank()
        self._render()

    # ---------- отрисовка ----------

    def _render(self) -> None:
        d = self.draft
        liters = d.unit == Unit.LITERS
        self.field_order.setText("Полный бак" if d.full_tank else (_grouped(d.text) if d.text else "0"))
        self.sum_label.setText(d.summary())
        discount = d.discount_text()
        self.discount_label.setText(discount)
        self.discount_label.setVisible(bool(discount))
        for name, btn in self.fuel_buttons.items():
            btn.setChecked(name == d.fuel)
        self.btn_rub.setChecked(not liters)
        self.btn_lit.setChecked(liters)
        values = d.quick_values()
        for i, b in enumerate(self.quick_buttons):
            if i < len(values):
                b.setText(f"{_grouped(str(int(values[i])))} {'л' if liters else '₽'}")
                b.show()
            else:
                b.hide()
        self.btn_full.setChecked(d.full_tank)
        self.btn_postpay.setChecked(d.postpay)
        self.postpay_warning.setVisible(d.postpay)
        for wdg in (self.accepted_caption, self.field_accepted, self.acc_row):
            wdg.setVisible(d.cash)
        self.change_label.setVisible(d.cash)
        self.hint.setText("F2 или / — ₽ / литры" + (" · Tab — «Принято»" if d.cash else ""))
        self.btn_no_change.setEnabled(not d.full_tank)      # без суммы заказа «без сдачи» считать не от чего
        active = d.active if d.cash else "order"
        self.field_order.set_active(active == "order")
        if d.cash:
            self.field_accepted.set_active(active == "accepted")
            self.field_accepted.setText(_grouped(d.accepted_text) if d.accepted_text else "")
            text, color = self._change_text()
            self.change_label.setText(text)
            self.change_label.setStyleSheet(f"color: {color};")

    def _change_text(self) -> tuple[str, str]:
        d = self.draft
        acc = d.accepted_value()
        if d.full_tank:
            if acc is None or acc <= 0:
                return "Укажите принятую сумму", _red()
            return f"Полный бак на {fmt_money(acc)} ₽", _green()
        if acc is None:
            return "Сдача: без сдачи", tok("ink")
        change = d.change()
        if change is None:
            return "Сдача: —", tok("ink")
        if change < 0:
            return "Принято меньше суммы заказа", _red()
        return f"Сдача {fmt_money(change)} ₽", _green()

    # ---------- действия ----------

    def _changed(self) -> None:
        self.err_label.setText("")
        self._render()

    def _type(self, ch: str) -> None:
        self.draft.type_key(ch)
        self._changed()

    def _activate(self, field: str) -> None:
        if self.draft.cash:
            self.draft.active = field
            self._render()

    def _set_unit(self, unit: Unit) -> None:
        if self.draft.unit != unit:
            self.draft.toggle_unit()
        self._changed()

    def _quick(self, i: int) -> None:
        values = self.draft.quick_values()
        if i < len(values):
            self.draft.set_quick(values[i])
        self._changed()

    def _accepted_quick(self, v: int) -> None:
        self.draft.set_accepted_quick(v)
        self.draft.active = "accepted"
        self._changed()

    def _no_change(self) -> None:
        self.draft.set_no_change()
        self.draft.active = "accepted"
        self._changed()

    def preset_full_tank(self) -> None:
        self.draft.set_full_tank()
        self._changed()

    def _toggle_postpay(self) -> None:
        self.draft.toggle_postpay()
        self._changed()

    def _pick_fuel(self, name: str) -> None:
        self.draft.select_fuel(name)
        self._changed()

    def _toggle(self) -> None:
        self.draft.toggle_unit()
        self._changed()

    # ---------- клавиши ----------

    def try_accept(self) -> None:
        d = self.draft
        err = d.error()
        if err:
            self.err_label.setText(err)
            return
        if d.needs_confirm() and not type(self).ask_confirm(self, d._typed()):
            return
        self.accept()

    def event(self, e) -> bool:  # noqa: D401
        # Tab — не обход фокуса, а переход «заказ» <-> «Принято»
        if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self.draft.switch_field()
            self._render()
            return True
        return super().event(e)

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._opened_at = time.monotonic()
        app = QApplication.instance()
        app.installEventFilter(self)
        QTimer.singleShot(round(CLICK_GUARD_S * 1000) + 20, lambda: self._drop_filter(app))

    def _drop_filter(self, app) -> None:
        """Защитное время вышло — фильтр больше не нужен (не висит на всём приложении)."""
        try:
            app.removeEventFilter(self)
        except RuntimeError:                       # окно уже удалено
            pass

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802
        """Щелчок, пришедший сразу после открытия (хвост двойного щелчка по основанию), игнорируется."""
        if (ev.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick)
                and isinstance(obj, QWidget) and (obj is self or self.isAncestorOf(obj))):
            if time.monotonic() - self._opened_at < CLICK_GUARD_S:
                return True
        return False

    def keyPressEvent(self, e) -> None:  # noqa: N802
        key, txt = e.key(), e.text()
        if key == Qt.Key_Escape:
            self.reject()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.try_accept()
            return
        if key == Qt.Key_F2 or txt == "/":
            self._toggle()
            return
        if key == Qt.Key_Backspace:
            self._type("\b")
        elif txt and txt in "0123456789,.":
            self._type(txt)
