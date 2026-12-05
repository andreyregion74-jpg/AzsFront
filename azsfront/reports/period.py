"""Период отчёта: одна смена или несколько подряд, наливы периода и вне смен. Без Qt."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from ..shift.journal import ShiftJournal, fills_of
from ..shift.model import Shift


@dataclass(frozen=True)
class Period:
    shifts: tuple[Shift, ...]
    start: datetime                 # открытие первой смены
    end: datetime                   # закрытие последней смены, у открытой — «сейчас»

    @property
    def first(self) -> Shift:
        return self.shifts[0]

    @property
    def last(self) -> Shift:
        return self.shifts[-1]

    @property
    def label(self) -> str:
        a, b = self.first.number, self.last.number
        return f"Смена № {a}" if a == b else f"Смены № {a}–{b}"

    @property
    def range_text(self) -> str:
        return f"{self.start:%d.%m.%Y %H:%M} — {self.end:%d.%m.%Y %H:%M}"


@dataclass
class Ctx:
    """Общие данные построения отчётов."""
    journal: object                 # controller.Journal
    sj: ShiftJournal
    config: dict
    now: datetime
    station: str
    by: str = ""


def make_period(sj: ShiftJournal, first_id: int, last_id: int, now: datetime) -> Period:
    """Смены с id от first_id до last_id включительно (по возрастанию; концы можно поменять местами)."""
    lo, hi = sorted((first_id, last_id))
    shifts = tuple(sorted((s for s in sj.all() if lo <= s.id <= hi), key=lambda s: s.id))
    if not shifts:
        raise KeyError((first_id, last_id))
    last = shifts[-1]
    end = datetime.fromisoformat(last.closed_at) if last.closed_at else now
    return Period(shifts, datetime.fromisoformat(shifts[0].opened_at), end)


def fills_in(journal, period: Period, now: datetime) -> list[dict]:
    """Наливы смен периода подряд (между сменами — не входят)."""
    stamp = now.isoformat(timespec="seconds")
    return [f for s in period.shifts for f in fills_of(journal, s, stamp)]


def outside(journal, period: Period) -> tuple[int, Decimal]:
    """Наливы вне смен внутри периода (строго между закрытием смены и открытием следующей): число и литры."""
    count, liters = 0, Decimal(0)
    for prev, nxt in zip(period.shifts, period.shifts[1:]):
        if not prev.closed_at:
            continue
        a, b = prev.closed_at, nxt.opened_at
        for f in journal.between(datetime.fromisoformat(a), datetime.fromisoformat(b)):
            if not a < (f["finished"] or "") < b:
                continue
            count += 1
            try:
                liters += Decimal(str(f["volume"])) if f["volume"] not in (None, "") else Decimal(0)
            except InvalidOperation:
                pass
    return count, liters
