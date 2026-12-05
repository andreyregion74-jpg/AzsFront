"""Расчёт цены со скидками: ступени, сложение, каскад денежного заказа, пересчёт по факту налива."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from ..protocols.common import PresetKind, money
from .model import ALL_FUELS, Discount, Step

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Applied:
    """Сработавшая скидка и её вклад, ₽ на литр."""

    code: int
    name: str
    per_liter: Decimal


def _fuel_steps(d: Discount, fuel: str) -> list[Step]:
    exact = [s for s in d.steps if s.fuel == fuel]
    return exact or [s for s in d.steps if s.fuel == ALL_FUELS]


def step_for(d: Discount, fuel: str, liters: Decimal) -> Step | None:
    """Ступень скидки для топлива и литров: точное топливо важнее «*», берётся наибольший порог."""
    ok = [s for s in _fuel_steps(d, fuel) if s.start <= liters]
    return max(ok, key=lambda s: s.start) if ok else None


def price_at(discounts: Sequence[Discount], fuel: str, base: Decimal,
             liters: Decimal) -> tuple[Decimal, tuple[Applied, ...]]:
    """Цена за литр со скидками и вклады сработавших скидок (их сумма равна base - цена)."""
    fired = [(d, s) for d in discounts if (s := step_for(d, fuel, liters))]
    if not fired:
        return base, ()
    price = base - sum((s.value if s.kind == "rub" else base * s.value / 100
                        for _, s in fired if s.kind != "fix"), Decimal(0))
    fixes = [s.value for _, s in fired if s.kind == "fix"]
    fix_wins = bool(fixes) and min(fixes) <= price
    if fix_wins:
        price = min(fixes)
    price = min(max(price, CENT).quantize(CENT, rounding=ROUND_CEILING), base)
    left = base - price
    contribs: list[Decimal] = []
    for _, s in fired:
        if s.kind == "fix":
            contribs.append(Decimal(0))     # остаток до цены добавится ниже
            continue
        c = s.value if s.kind == "rub" else base * s.value / 100
        c = min(c.quantize(CENT, rounding=ROUND_HALF_UP), left)
        contribs.append(c)
        left -= c
    if fix_wins:
        i = next(i for i, (_, s) in enumerate(fired) if s.kind == "fix" and s.value == min(fixes))
        contribs[i] = left
        left = Decimal(0)
    if left:                                # разница округления — на последнюю, давшую вклад
        last = next((i for i in reversed(range(len(contribs))) if contribs[i] > 0), len(contribs) - 1)
        contribs[last] += left
    return price, tuple(Applied(d.code, d.name, c) for (d, _), c in zip(fired, contribs) if c > 0)


@dataclass(frozen=True)
class Pricing:
    """Расчёт скидки для заказа; несёт снимок скидок, чтобы пересчитать цену по факту налива."""

    fuel: str
    base: Decimal
    price: Decimal
    applied: tuple[Applied, ...]
    discounts: tuple[Discount, ...]

    def by_fact(self, volume: Decimal, amount: Decimal,
                price: Decimal | None = None) -> tuple[Decimal, Decimal, Pricing]:
        """Цена, сумма и расчёт по факту налива: порог добавляется, но заказанная цена не повышается.
        price — цена, с которой налила колонка: без пересчёта она и возвращается (None — цена заказа)."""
        pf, a = price_at(self.discounts, self.fuel, self.base, volume)
        if pf < self.price:
            return pf, money(volume * pf), replace(self, price=pf, applied=a)
        return (self.price if price is None else price), amount, self

    def on_step(self, decimals: int | None) -> Pricing:
        """Цена, как её примет колонка: вверх до шага цены линии (`decimals` знаков), не выше базовой.
        Шаг не известен — расчёт как есть."""
        if isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0:
            return self
        up = self.price.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_CEILING)
        return replace(self, price=min(up, self.base))

    def total(self, volume: Decimal, amount: Decimal) -> Decimal:
        """Скидка по наливу, ₽."""
        return max(money(self.base * volume) - amount, Decimal(0))

    def split(self, volume: Decimal, amount: Decimal) -> list[tuple[Applied, Decimal]]:
        """Скидка по наливу в рублях по каждой скидке (без нулевых); остаток округления — последней."""
        if not self.applied:
            return []
        left = self.total(volume, amount)
        out = []
        for i, a in enumerate(self.applied):
            s = left if i == len(self.applied) - 1 else min(money(a.per_liter * volume), left)
            out.append((a, s))
            left -= s
        return [(a, s) for a, s in out if s > 0]       # нулевые вклады в журнал не пишутся

    def names(self) -> str:
        return ", ".join(a.name for a in self.applied)


def quote(discounts: Sequence[Discount], fuel: str, base: Decimal, kind: PresetKind,
          value: Decimal) -> Pricing | None:
    """Расчёт скидки для заказа; None — скидок для топлива нет (или порог литрового заказа не взят)."""
    ds = tuple(discounts)
    if not any(_fuel_steps(d, fuel) for d in ds):
        return None
    if kind == PresetKind.VOLUME:
        price, applied = price_at(ds, fuel, base, value)
        if not applied:
            return None
    else:
        price, applied = price_at(ds, fuel, base, Decimal(0))
        if kind == PresetKind.MONEY and price > 0:
            for _ in range(5):              # каскад: больше литров — может сработать порог
                liters = (value / price).quantize(CENT, rounding=ROUND_HALF_UP)
                p, a = price_at(ds, fuel, base, liters)
                if p >= price:
                    break
                price, applied = p, a
    return Pricing(fuel, base, price, applied, ds)
