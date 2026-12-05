"""Корзина заказа: основание оплаты, строки, итого. Всегда видны минимум 2 строки."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (QFrame, QHeaderView, QLabel, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ..discounts.calc import Pricing
from ..protocols.common import PresetKind, money
from .postmodel import fmt_liters, fmt_money
from .theme import num_font, px, px_font

HEAD_H, ROW_H, TABLE_HEAD_H, TOTAL_H = 20, 24, 24, 24
MIN_ROWS = 2


def _num(s: str) -> Decimal:
    try:
        return Decimal(s.replace(" ", "").replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return Decimal(0)


@dataclass
class OrderLine:
    """Заказ ГСМ выбранного поста: топливо, цена (со скидкой), вид дозы (рубли / литры / полный бак) и её значение;
    pricing — расчёт скидки заказа (тогда в корзине базовая цена и строка «Скидка (…)»)."""
    fuel: str
    price: Decimal
    kind: PresetKind
    value: Decimal
    pricing: Pricing | None = None


class Basket(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.head = QLabel("Корзина")
        self.head.setObjectName("cartTitle")            # макет: «Корзина ТРК N» — мелкий приглушённый заголовок
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Наименование", "Цена", "Кол-во", "Сумма"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setShowGrid(False)                    # без сетки: шапка столбцов, строки, итог
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.total = QLabel()
        self.total.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lay.addWidget(self.head)
        lay.addWidget(self.table, 1)                     # по строкам (_fit_table): растёт до maximumHeight
        lay.addWidget(self.total)                        # «Итого» сразу под строками
        lay.addStretch(0)                                # ниже — пустой фон
        self.relook()
        self.set_lines("", [])

    def relook(self) -> None:
        """Размеры и шрифты по текущему размеру шрифта (обычный / крупный)."""
        self.head.setFixedHeight(px(HEAD_H))
        self.head.setFont(px_font(13, bold=True))
        self.table.setFont(num_font(13))                 # цифры — табличные, по правому краю
        hh = self.table.horizontalHeader()
        hh.setFont(px_font(13, bold=True))
        hh.setDefaultAlignment(Qt.AlignRight | Qt.AlignVCenter)     # цена, кол-во, сумма — по правому краю
        first = self.table.horizontalHeaderItem(0)
        if first is not None:
            first.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setFixedHeight(px(TABLE_HEAD_H))
        self.table.verticalHeader().setDefaultSectionSize(px(ROW_H))
        self.table.setMinimumHeight(px(TABLE_HEAD_H) + MIN_ROWS * px(ROW_H) + 2)
        self.total.setFixedHeight(px(TOTAL_H))
        self.total.setFont(num_font(13, bold=True))
        self.setMinimumHeight(px(HEAD_H) + self.table.minimumHeight() + px(TOTAL_H) + 4)
        self._fit_table()
        self.updateGeometry()

    def _fit_table(self) -> None:
        """Высота таблицы — по строкам (не меньше MIN_ROWS): «Итого» встаёт сразу под ними; не помещаются —
        таблица сжимается до места и прокручивается."""
        rows = max(self.table.rowCount(), MIN_ROWS)
        self.table.setMaximumHeight(px(TABLE_HEAD_H) + rows * px(ROW_H) + 2)

    def sizeHint(self):  # noqa: N802
        return QSize(super().sizeHint().width(), self.minimumHeight())     # лишнюю высоту берёт корзина целиком

    def show_order(self, pump: int, basis_name: str, line: OrderLine | None) -> None:
        """Строка «ТОПЛИВО (ТРК N) · цена · литры · сумма» заказа поста; нет заказа — пустая корзина."""
        if line is None:
            self.set_lines("", [])
            return
        p = line.pricing if line.pricing is not None and line.pricing.applied else None
        base = p.base if p is not None else line.price
        name, price = f"{line.fuel} (ТРК {pump})", fmt_money(base)
        total: Decimal | None = None                        # сумма со скидкой (итог)
        discount = ""
        if line.kind == PresetKind.FULL:
            row = (name, price, "полный", "—")
            if p is not None and base > line.price:
                discount = f"−{fmt_money(base - line.price)} ₽/л"
        elif line.kind == PresetKind.MONEY:
            liters = (line.value / line.price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if line.price else None
            total = money(line.value)
            gross = money(liters * base) if p is not None and liters is not None else total
            row = (name, price, fmt_liters(liters) if liters is not None else "—", fmt_money(gross))
            if gross > total:
                discount = f"−{fmt_money(gross - total)}"
        else:
            gross, total = money(line.value * base), money(line.value * line.price)
            row = (name, price, fmt_liters(line.value), fmt_money(gross))
            if gross > total:
                discount = f"−{fmt_money(gross - total)}"
        rows = [row]
        if p is not None and discount:
            rows.append((f"Скидка ({p.names()})", "", "", discount))
        self.set_lines(basis_name, rows)
        self.head.setText(f"Корзина ТРК {pump} · {basis_name}" if basis_name else f"Корзина ТРК {pump}")
        self.total.setText(f"Итого: {fmt_money(total)} ₽" if total is not None else "Итого: —")

    def set_lines(self, basis: str, lines: list[tuple[str, str, str, str]]) -> None:
        self.head.setText(f"Корзина · {basis}" if basis else "Корзина")
        self.table.setRowCount(max(len(lines), MIN_ROWS))
        for r in range(self.table.rowCount()):
            row = lines[r] if r < len(lines) else ("", "", "", "")
            for c, text in enumerate(row):
                it = QTableWidgetItem(text)
                if c:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, it)
        self._fit_table()
        total = sum((_num(x[3]) for x in lines), Decimal(0))
        self.total.setText(f"Итого: {fmt_money(total)} ₽" if lines else "Итого: —")
