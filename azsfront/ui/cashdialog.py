"""Окно «Инкассация» (бывшее «Движение наличных»): два поля — «Внесено в кассу» и «Инкассация», под ними
«Принято по смене», наличные за ГСМ и крупно «Остаток наличных в кассе».

Инкассация хранится в поле «сдано в банк»; «сдано в кассу предприятия» прежних смен при правке складывается в неё.
«Дополнительная выручка» на экране больше не вводится, записанная раньше сохраняется. Расчёт и проверка —
`shift/cash.py`; запись — в базу смены (переписывается, пока смена открыта)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from PySide6.QtWidgets import QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from PySide6.QtCore import Qt

from ..shift.cash import cash_summary, prev_to_next, validate
from ..shift.journal import fills_of
from ..shift.model import CashMovement
from . import theme
from .postmodel import fmt_money

CLOSED_TEXT = "Смена закрыта"
BAD_AMOUNT = "Неверная сумма: «{text}» — рубли и копейки, например 18000,00"
INPUTS = (("extra", "Дополнительная выручка"), ("cash_in", "Внесено в кассу"), ("to_bank", "Инкассация"),
          ("to_office", "Сдано в кассу предприятия"))
SHOWN = ("cash_in", "to_bank")             # на экране — только «Внесено в кассу» и «Инкассация»
TITLE = "Инкассация"


def parse_amount(text: str) -> Decimal:
    """«18 000,50» / «18000.50» / пусто (= 0) -> Decimal. Не число или больше двух знаков копеек — ValueError."""
    t = text.replace(" ", "").replace(" ", "").replace(",", ".")
    if not t:
        return Decimal(0)
    try:
        value = Decimal(t)
    except InvalidOperation:
        raise ValueError(BAD_AMOUNT.format(text=text.strip())) from None
    if not value.is_finite() or value.as_tuple().exponent < -2:
        raise ValueError(BAD_AMOUNT.format(text=text.strip()))
    return value


def _edit_text(value: Decimal) -> str:
    return f"{value:.2f}".replace(".", ",")


class CashDialog(QDialog):
    def __init__(self, service, config: dict, journal):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.setFont(theme.px_font(16))
        self.service, self.config, self.journal = service, config, journal
        self.shift = service.current()
        self.state_label = QLabel()
        self.lbl_accepted, self.lbl_fuel_cash = QLabel(), QLabel()
        self.lbl_revenue, self.lbl_received, self.lbl_to_next = QLabel(), QLabel(), QLabel()
        self.lbl_cashless = QLabel()
        for name, _ in INPUTS:
            setattr(self, name, QLineEdit())
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {theme.tok('red_msg')[0]};")
        self.btn_save = QPushButton("Сохранить")
        self.btn_cancel = QPushButton("Отмена")
        for b in (self.btn_save, self.btn_cancel):
            b.setFont(theme.button_font(16))
            b.setMinimumSize(theme.px(150), theme.px(46))
        self.state_label.setObjectName("tankHead")
        self.state_label.setFont(theme.px_font(21, bold=True))
        self.state_label.setAlignment(Qt.AlignCenter)
        self.state_label.setStyleSheet(f"QLabel#tankHead{{background:{theme.tok('ptitle-bg')};"
                                       f"color:{theme.tok('ptitle-text')};border-radius:{theme.px(8)}px;"
                                       f"padding:{theme.px(10)}px;}}")
        for name in SHOWN:
            e = getattr(self, name)
            e.setFont(theme.num_font(16))
            e.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            e.setMinimumSize(theme.px(220), theme.px(40))
        for name, _ in INPUTS:
            if name not in SHOWN:
                getattr(self, name).hide()        # прежние поля: значения живут, на экране их нет

        form = QFormLayout()
        form.setVerticalSpacing(theme.px(10))
        form.addRow("Внесено в кассу, ₽", self.cash_in)
        form.addRow("Инкассация, ₽", self.to_bank)
        info = QFormLayout()
        info.addRow("Принято по смене", self.lbl_accepted)
        info.addRow("Наличные за ГСМ", self.lbl_fuel_cash)
        for lb in (self.lbl_accepted, self.lbl_fuel_cash):
            lb.setFont(theme.num_font(15, bold=True))
            lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.to_next_row = QHBoxLayout()               # итог — крупно, плашкой
        cap = QLabel("Остаток наличных в кассе")
        cap.setFont(theme.px_font(16, bold=True))
        self.lbl_to_next.setFont(theme.num_font(17, bold=True))
        self.lbl_to_next.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        total = QFrame()                               # рамка, а не QLabel: высота считается по содержимому
        total.setObjectName("cashTotal")
        total.setStyleSheet(f"QFrame#cashTotal{{background:{theme.tok('ptitle-bg')};border-radius:{theme.px(8)}px;}}")
        tl = QHBoxLayout(total)
        tl.setContentsMargins(theme.px(12), theme.px(8), theme.px(12), theme.px(8))
        tl.addWidget(cap)
        tl.addStretch(1)
        tl.addWidget(self.lbl_to_next)
        for lb in (self.lbl_revenue, self.lbl_received):    # прежние расчётные строки — для отчётов и проверок
            lb.hide()
        self.lbl_cashless.setStyleSheet(f"color:{theme.tok('text_muted')};")
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.btn_save)
        buttons.addWidget(self.btn_cancel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.px(20), theme.px(16), theme.px(20), theme.px(16))
        lay.setSpacing(theme.px(12))
        lay.addWidget(self.state_label)
        lay.addLayout(form)
        lay.addLayout(info)
        lay.addWidget(total)
        lay.addWidget(self.lbl_cashless)
        lay.addWidget(self.error_label)
        lay.addLayout(buttons)
        self.setMinimumWidth(theme.px(560))
        self.error_label.hide()                        # пустая строка ошибки места не занимает

        self.btn_save.clicked.connect(self.save)
        self.btn_cancel.clicked.connect(self.reject)
        if self.shift is None:
            self.state_label.setText(CLOSED_TEXT)
            for name, _ in INPUTS:
                getattr(self, name).setEnabled(False)
            self.btn_save.setEnabled(False)
            return
        self.state_label.setText(f"{TITLE} · смена № {self.shift.number}")
        self.prev = prev_to_next(service.sj, config, journal)
        self.fills = fills_of(journal, self.shift, self._now())
        saved = service.sj.cash(self.shift.id)
        if saved is not None:                       # записанное — для подтверждения или правки
            for name, _ in INPUTS:
                getattr(self, name).setText(_edit_text(getattr(saved, name)))
            # прежнее «сдано в кассу предприятия» — тоже инкассация: одно поле на экране
            self.to_bank.setText(_edit_text(saved.to_bank + saved.to_office))
            self.to_office.setText(_edit_text(Decimal(0)))
        for name, _ in INPUTS:
            getattr(self, name).textChanged.connect(self.recalc)
        self.recalc()

    def _now(self) -> str:
        return self.service.clock_now().isoformat(timespec="seconds")

    def movement(self) -> CashMovement:
        """Введённое движение; ошибка ввода — ValueError с текстом оператору."""
        values = {name: parse_amount(getattr(self, name).text()) for name, _ in INPUTS}
        return CashMovement(**values, accepted_from_prev=self.prev, saved_at=self._now())

    def recalc(self) -> None:
        try:
            mv = self.movement()
            self.error_label.clear()
            self.error_label.hide()
        except ValueError as e:
            self.error_label.setText(str(e))
            self.error_label.show()
            mv = None
        s = cash_summary(self.config, self.fills, self.prev, mv)
        self.lbl_accepted.setText(f"{fmt_money(s.accepted_from_prev)} ₽")
        self.lbl_fuel_cash.setText(f"{fmt_money(s.fuel_cash)} ₽")
        self.lbl_cashless.setText(f"Справочно: выручка безналом {fmt_money(s.cashless)} ₽ (в итоги не входит)")
        for lb, value in ((self.lbl_revenue, s.revenue), (self.lbl_received, s.received),
                          (self.lbl_to_next, s.to_next)):
            lb.setText(f"{fmt_money(value)} ₽" if mv is not None else "—")
        self._fit()

    def _fit(self) -> None:
        """Окно не меньше содержимого: весь текст виден сразу, без растягивания руками."""
        self.layout().activate()
        need = self.layout().totalSizeHint()
        if need.height() > self.height() or need.width() > self.width():
            self.resize(max(self.width(), need.width()), max(self.height(), need.height()))

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._fit()

    def save(self) -> None:
        if self.shift is None:
            return
        try:
            mv = self.movement()
        except ValueError as e:
            self.error_label.setText(str(e))
            return
        err = validate(mv, cash_summary(self.config, self.fills, self.prev, mv))
        if err:
            self.error_label.setText(err)
            return
        self.service.sj.save_cash(self.shift.id, mv)
        self.accept()
