"""Черновик заказа: что оператор набрал в окне заказа и проверки перед отправкой (без Qt)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

from ..bases import Basis
from ..discounts.calc import Pricing, quote
from ..discounts.model import Discount
from ..protocols.common import PresetKind, money
from .postmodel import fmt_liters, fmt_money

MAX_INT_DIGITS = 7
MAX_FRAC_DIGITS = 3  # «1000.555» набрать можно, округлится при отправке


class Unit(str, Enum):
    MONEY = "money"
    LITERS = "liters"


def _comma(v: Decimal) -> str:
    text = f"{v:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def reorder_from(row: dict) -> tuple[Unit, str] | None:
    """Строка журнала -> (единица, текст остатка) для «Повторить заказ»; None — повторять нечего."""
    if row.get("paid") not in ("", None):
        return None                                 # постоплата: недолива с возвратом нет
    if row.get("underfilled") != "1":
        return None                                 # недолив решает станция; строки до миграции — не недолив
    try:
        refund = Decimal(str(row["refund"]))
        if refund <= 0:
            return None
        if row["preset_kind"] == PresetKind.VOLUME.value:
            rest = Decimal(row["preset_value"]) - Decimal(row["volume"])
            return (Unit.LITERS, _comma(rest)) if rest > 0 else None
    except (ArithmeticError, TypeError, ValueError):
        return None                                 # испорченная строка журнала — повторять нечего
    return Unit.MONEY, _comma(refund)


class OrderDraft:
    def __init__(self, fuels: list[tuple[str, Decimal]], ws: dict, basis: Basis,
                 unit: Unit | None = None, preselected_fuel: str | None = None,
                 discounts: Sequence[Discount] = (), price_decimals: int | None = None):
        self.fuels = list(fuels)
        self.discounts = tuple(discounts)  # скидки основания (basis_discounts)
        self.price_decimals = price_decimals    # шаг цены колонки: цена со скидкой — как её примет колонка
        self.ws = ws
        self.basis = basis
        self.unit = unit if unit is not None else Unit(ws["order_unit"])
        self.text = ""
        self.full_tank = False
        self.postpay = False            # постоплата: платят после налива, «Принято» не участвует
        self.accepted_text = ""
        self.active = "order"           # куда пишет type_key: "order" | "accepted"
        names = [n for n, _ in self.fuels]
        if preselected_fuel in names:
            self.fuel: str | None = preselected_fuel
        else:
            self.fuel = names[0] if len(names) == 1 else None

    # --- ввод ---
    @property
    def cash(self) -> bool:
        return self.basis.short == "НАЛ" and not self.postpay

    def toggle_postpay(self) -> None:
        if not self.basis.postpay:
            return
        self.postpay = not self.postpay
        self.active = "order"
        self.accepted_text = ""

    def _edit(self, text: str, ch: str) -> str | None:
        """Новый текст поля после нажатия или None, если нажатие не принято."""
        if ch == "\b":
            return text[:-1]
        if ch in ",.":
            if "," in text:
                return None
            return (text or "0") + ","
        if len(ch) == 1 and ch in "0123456789":
            whole, sep, frac = text.partition(",")
            if sep:
                if len(frac) >= MAX_FRAC_DIGITS:
                    return None
            elif len(whole) >= MAX_INT_DIGITS and whole != "0":
                return None
            return ("" if text == "0" else text) + ch
        return None

    def type_key(self, ch: str) -> None:
        if self.active == "accepted" and self.cash:
            new = self._edit(self.accepted_text, ch)
            if new is not None:
                self.accepted_text = new
            return
        new = self._edit(self.text, ch)
        if new is None:
            return
        self.text = new
        self.full_tank = False

    def switch_field(self) -> None:
        if self.cash:
            self.active = "accepted" if self.active == "order" else "order"

    def set_accepted_quick(self, v: int) -> None:
        self.accepted_text = str(int(v))

    def set_no_change(self) -> None:
        m = self.order_money()
        if m is not None:
            self.accepted_text = f"{m:f}".rstrip("0").rstrip(".").replace(".", ",")

    def quick_accepted(self) -> list[int]:
        return list(self.ws["quick_accepted"])

    def accepted_value(self) -> Decimal | None:
        if not self.accepted_text.strip(","):
            return None
        return Decimal(self.accepted_text.replace(",", ".").rstrip(".")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)

    def order_money(self) -> Decimal | None:
        return None if self.full_tank else self.money_equiv()

    def change(self) -> Decimal | None:
        acc, total = self.accepted_value(), self.order_money()
        if acc is None or total is None:
            return None
        return money(acc - total)

    def toggle_unit(self) -> None:
        self.unit = Unit.LITERS if self.unit == Unit.MONEY else Unit.MONEY

    def quick_values(self) -> list[int]:
        key = "quick_money" if self.unit == Unit.MONEY else "quick_liters"
        return list(self.ws[key])

    def set_quick(self, v: int) -> None:
        self.text = str(int(v))
        self.full_tank = False

    def set_full_tank(self) -> None:
        self.full_tank = True
        self.text = ""
        if self.cash:
            self.active = "accepted"        # дальше оператор вводит принятую сумму, а не заказ

    def select_fuel(self, name: str) -> None:
        if any(n == name for n, _ in self.fuels):
            self.fuel = name

    # --- значения ---
    def price(self) -> Decimal | None:
        return next((p for n, p in self.fuels if n == self.fuel), None)

    def _quote(self, kind: PresetKind, value: Decimal) -> Pricing | None:
        base = self.price()
        if not self.discounts or self.fuel is None or base is None:
            return None
        p = quote(self.discounts, self.fuel, base, kind, value)
        return p.on_step(self.price_decimals) if p is not None else None

    def pricing(self) -> Pricing | None:
        """Расчёт скидки по выбранному топливу, единице и значению; нет значения — цена при 0 л."""
        v = self.value()
        if self.full_tank or v is None:
            return self._quote(PresetKind.FULL, Decimal(0))
        return self._quote(PresetKind.MONEY if self.unit == Unit.MONEY else PresetKind.VOLUME, v)

    def sale_price(self) -> Decimal | None:
        """Цена со скидкой (без скидки — базовая)."""
        p = self.pricing()
        return p.price if p is not None else self.price()

    def discount_text(self) -> str:
        """«Скидка: Зелёные 80 к, От 20 л — 54,20 ₽/л вместо 56,00»; скидка не сработала — пусто."""
        p = self.pricing()
        if p is None or not p.applied or p.price >= p.base:
            return ""
        return f"Скидка: {p.names()} — {fmt_money(p.price)} ₽/л вместо {fmt_money(p.base)}"

    def as_pricing(self) -> Pricing | None:
        """Расчёт скидки для того, что вернёт as_preset; у наличного «полного бака» — как у полного бака."""
        kind, value = self.as_preset()
        if self.full_tank:
            kind, value = PresetKind.FULL, Decimal(0)
        return self._quote(kind, value)

    def value(self) -> Decimal | None:
        if self.full_tank or not self.text.strip(","):
            return None
        # одно округление (2 знака, HALF_UP) для всего: сумма, проверки и то, что уйдёт в as_preset
        return Decimal(self.text.replace(",", ".").rstrip(".")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)

    def money_equiv(self) -> Decimal | None:
        """Сумма в рублях: литры × цена со скидкой, для рублей — сама сумма."""
        v, price = self.value(), self.sale_price()
        if v is None:
            return None
        if self.unit == Unit.MONEY:
            return money(v)
        return None if price is None else money(v * price)

    def _typed(self) -> str:
        whole, sep, frac = self.text.partition(",")
        shown = f"{int(whole or 0):,}".replace(",", " ")
        return shown + ("," + frac if frac else "")

    def summary(self) -> str:
        v, price = self.value(), self.sale_price()
        if v is None or not price:
            return ""
        if self.unit == Unit.LITERS:
            return f"{self._typed()} л = {fmt_money(self.money_equiv())} ₽"
        return f"{self._typed()} ₽ ≈ {fmt_liters(v / price)} л {self.fuel}"

    # --- проверки ---
    def error(self) -> str:
        if self.fuel is None:
            return "Выберите топливо"
        acc = self.accepted_value() if self.cash else None
        if self.full_tank:
            if self.cash and (acc is None or acc <= 0):
                return "Укажите принятую сумму"
            return ""
        v = self.value()
        if v is None:
            return "Введите сумму"
        if v <= 0:
            return "Сумма должна быть больше нуля"
        total = self.order_money()
        if acc is not None and total is not None and acc < total:
            return "Принято меньше суммы заказа"
        return ""

    def needs_confirm(self) -> bool:
        v = self.value()
        return self.unit == Unit.LITERS and v is not None and v > Decimal(str(self.ws["liters_confirm"]))

    def as_preset(self) -> tuple[PresetKind, Decimal]:
        if self.full_tank:
            if self.cash:
                acc = self.accepted_value()
                if acc is None or acc <= 0:
                    raise ValueError("принятая сумма не введена")
                return PresetKind.MONEY, money(acc)
            return PresetKind.FULL, Decimal(0)
        v = self.value()
        if v is None:
            raise ValueError("сумма не введена")
        if self.unit == Unit.MONEY:
            return PresetKind.MONEY, money(v)
        return PresetKind.VOLUME, v
