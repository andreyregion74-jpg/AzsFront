"""Движение наличных за смену (спецификация §7): расчёт итогов и проверка ввода."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..protocols.common import money
from .journal import fills_of
from .model import CashMovement, Shift

ZERO = Decimal(0)


@dataclass
class CashSummary:
    accepted_from_prev: Decimal     # принято по смене (к передаче прошлой)
    fuel_cash: Decimal              # выручка за ГСМ наличными
    extra: Decimal                  # дополнительная выручка
    cash_in: Decimal                # внесено в кассу
    revenue: Decimal                # итого выручка за смену
    received: Decimal               # итого поступило средств
    to_bank: Decimal
    to_office: Decimal
    to_next: Decimal                # к передаче по смене
    cashless: Decimal               # справочно: безнал, в итоги не входит


def cash_summary(config: dict, fills: list[dict], prev_to_next: Decimal, mv: CashMovement | None) -> CashSummary:
    """Итоги движения наличных. Налив без известного основания в выручку не входит."""
    payments = config.get("payments") or {}
    fuel_cash = cashless = ZERO
    for f in fills:
        p = payments.get(f.get("payment"))
        if p is None:
            continue
        amount = Decimal(str(f.get("amount") or 0))
        if p.get("kind") == "cash" and not p.get("tech"):
            fuel_cash += amount
        elif p.get("kind") == "cashless":
            cashless += amount
    mv = mv or CashMovement()
    fuel_cash = money(fuel_cash)
    revenue = fuel_cash + mv.extra
    received = prev_to_next + revenue + mv.cash_in
    return CashSummary(accepted_from_prev=prev_to_next, fuel_cash=fuel_cash, extra=mv.extra, cash_in=mv.cash_in,
                       revenue=revenue, received=received, to_bank=mv.to_bank, to_office=mv.to_office,
                       to_next=received - mv.to_bank - mv.to_office, cashless=money(cashless))


def to_next_of(sj, config: dict, journal, shift: Shift) -> Decimal:
    """«К передаче по смене» закрытой смены. Есть запись движения — «принято» берётся из неё, иначе остаток
    переносится с предыдущей смены. Идём назад до первой смены с записью (или самой старой) и считаем вперёд."""
    older_first = [s for s in reversed(sj.all()) if s.id <= shift.id]
    start = 0
    for i in range(len(older_first) - 1, -1, -1):
        if sj.cash(older_first[i].id) is not None:
            start = i
            break
    prev = ZERO
    for s in older_first[start:]:
        mv = sj.cash(s.id)
        if mv is not None:
            prev = mv.accepted_from_prev
        prev = cash_summary(config, fills_of(journal, s, s.closed_at or s.opened_at), prev, mv).to_next
    return prev


def prev_to_next(sj, config: dict, journal) -> Decimal:
    """«К передаче» последней закрытой смены (0, если закрытых нет) — «принято по смене» для следующей."""
    last = sj.last_closed()
    return to_next_of(sj, config, journal, last) if last else ZERO


def validate(mv: CashMovement, summary: CashSummary) -> str:
    """Пустая строка — ввод годится, иначе текст ошибки оператору."""
    if any(v < 0 for v in (mv.extra, mv.cash_in, mv.to_bank, mv.to_office)):
        return "Суммы не могут быть отрицательными"
    if summary.to_next < 0:
        return "Сдано больше, чем поступило"
    return ""
