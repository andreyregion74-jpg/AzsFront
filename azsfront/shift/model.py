"""Модель смены: смена, показание суммарника, движение наличных."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

OPEN, CLOSED = "open", "closed"
TRK, NONE = "trk", "none"      # источник показания: с колонки / колонка не передала данные


@dataclass
class Shift:
    id: int
    number: int
    state: str
    opened_at: str
    opened_by: str
    opened_inn: str
    closed_at: str = ""
    closed_by: str = ""
    closed_inn: str = ""
    z_done: bool = False
    z_shift: int | None = None
    report_path: str = ""
    kassa_note: str = ""

    @property
    def is_open(self) -> bool:
        return self.state == OPEN


@dataclass
class CounterReading:
    pump: int
    nozzle: int
    fuel: str
    value: Decimal | None       # None — ТРК не передала данные


@dataclass
class CashMovement:
    extra: Decimal = Decimal(0)
    cash_in: Decimal = Decimal(0)
    to_bank: Decimal = Decimal(0)
    to_office: Decimal = Decimal(0)
    accepted_from_prev: Decimal = Decimal(0)
    saved_at: str = ""
