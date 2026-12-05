"""Числа для оператора: «1 234,50», «740,5». Без Qt — берут и контроллер, и модель окна."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def _fmt(x: Decimal | None, places: int) -> str:
    # округление HALF_UP
    if x is None:
        return ""
    q = Decimal(1).scaleb(-places)
    return f"{Decimal(x).quantize(q, rounding=ROUND_HALF_UP):,.{places}f}".replace(",", " ").replace(".", ",")


def fmt_money(x: Decimal | None) -> str:
    return _fmt(x, 2)


def fmt_liters(x: Decimal | None) -> str:
    return _fmt(x, 2)


def fmt_number(x: Decimal | None, places: int = 3) -> str:
    """Число в принятом виде («5 920», «740,5», «-12,5»): пробел в тысячах, запятая, без хвостовых нулей."""
    if x is None:
        return ""
    s = _fmt(x, places)
    return s.rstrip("0").rstrip(",") if "," in s else s
