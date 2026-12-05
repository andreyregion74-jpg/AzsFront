"""Суммарники ТРК и сверка «счётчик ↔ программа» (раздел 8 спецификации)."""

from __future__ import annotations

import traceback
from dataclasses import dataclass
from decimal import Decimal

from ..protocols.common import ProtocolError, Rejected, State
from ..ui.postmodel import fmt_liters
from .model import CounterReading

NO_DATA = "ТРК {pump} пист. {nozzle} не передала данные, показания не актуальны, возможно ТРК не поддерживает счётчики"
NORM = "в норме"
WENT_DOWN = "счётчик ТРК уменьшился — проверьте колонку"


@dataclass
class CounterRow:
    pump: int
    nozzle: int
    fuel: str
    start: Decimal | None
    end: Decimal | None
    by_counter: Decimal | None
    by_program: Decimal
    diff: Decimal | None
    verdict: str
    bad: bool


def read_counters(station) -> list[CounterReading]:
    """Суммарники (литры) всех пистолетов, в том числе запрещённых. Нет данных — value=None, ошибка наружу не идёт
    (сбой драйвера — `ValueError` и т. п. — пишется в журнал событий станции, как ошибки опроса)."""
    out = []
    for nz in station.nozzles:
        value = None
        if nz.status.state != State.OFFLINE:
            try:
                t = station.totals(nz)
                if t.valid:
                    value = Decimal(t.volume)
            except (ProtocolError, Rejected, OSError):
                value = None
            except Exception as e:  # noqa: BLE001 — сбой драйвера не срывает открытие/закрытие смены
                traceback.print_exc()
                station.on_event("error", (nz, f"ТРК {nz.pump} пист. {nz.number}: суммарники — "
                                               f"{e or e.__class__.__name__}"))
                value = None
        out.append(CounterReading(nz.pump, nz.number, nz.fuel, value))
    return out


def _program_liters(fills: list[dict], pump: int, nozzle: int) -> Decimal:
    return sum((Decimal(f["volume"] or 0) for f in fills
                if str(f["pump"]) == str(pump) and str(f["nozzle"]) == str(nozzle)), Decimal(0))


def reconcile(counters: list[dict], fills: list[dict], tolerance: Decimal,
              is_open: bool | None = None) -> list[CounterRow]:
    """Сверка по пистолетам. Открытая смена (`is_open` — из смены) — вердикта нет; у закрытой нет конца —
    «не передала данные». `is_open=None` (старые вызовы) — открыта, если конца нет ни у одного пистолета."""
    if is_open is None:
        is_open = all(c["end"] is None for c in counters)
    rows = []
    for c in counters:
        pump, nozzle, start, end = c["pump"], c["nozzle"], c["start"], c["end"]
        prog = _program_liters(fills, pump, nozzle)
        by_counter = diff = None
        if is_open:
            verdict, bad = "", False
        elif start is None or end is None:
            verdict, bad = NO_DATA.format(pump=pump, nozzle=nozzle), True
        else:
            by_counter = end - start
            diff = by_counter - prog
            if end < start:
                verdict, bad = WENT_DOWN, True
            elif abs(diff) <= tolerance:
                verdict, bad = NORM, False
            elif diff > 0:
                verdict, bad = f"перелив по ТРК {pump}: {fmt_liters(diff)} л", True
            else:
                verdict, bad = f"недолив по ТРК {pump}: {fmt_liters(-diff)} л", True
        rows.append(CounterRow(pump, nozzle, c["fuel"], start, end, by_counter, prog, diff, verdict, bad))
    return rows


def pump_totals(rows: list[CounterRow]) -> dict[int, Decimal | None]:
    """Разница по ТРК — сумма по пистолетам; None, если у какого-то пистолета нет данных."""
    out: dict[int, Decimal | None] = {}
    for r in rows:
        prev = out.get(r.pump, Decimal(0))
        out[r.pump] = None if prev is None or r.diff is None else prev + r.diff
    return out
