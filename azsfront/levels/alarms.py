"""Тревоги по показаниям уровнемера: нет связи, вода, перелив, мёртвый остаток. Без Qt."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .base import TankReading

DEFAULT_WATER_ALARM_MM = 50


@dataclass(frozen=True)
class Alarm:
    tank: int
    kind: str           # "offline" | "water" | "overfill" | "empty"
    text: str


def _num(v) -> Decimal:
    try:
        return Decimal(str(v).replace(",", "."))
    except (InvalidOperation, ValueError):
        return Decimal(0)


def evaluate(reading: TankReading, tank_cfg: dict, fill_limit: int, gauge_name: str) -> list[Alarm]:
    """Тревоги одного резервуара. При `ok=False` — только «нет связи»."""
    n = reading.tank
    head = f"Резервуар {n} {tank_cfg.get('fuel', '')}".rstrip()
    if not reading.ok:
        return [Alarm(n, "offline", f"{head}: нет связи с уровнемером «{gauge_name}»")]
    out: list[Alarm] = []
    water_limit = _num(tank_cfg.get("water_alarm_mm", DEFAULT_WATER_ALARM_MM))
    if water_limit > 0 and reading.water_mm is not None and reading.water_mm >= water_limit:
        out.append(Alarm(n, "water", f"{head}: вода {reading.water_mm.quantize(Decimal(1))} мм"))
    capacity = _num(tank_cfg.get("capacity", 0))
    if reading.volume_l is not None and capacity > 0 and reading.volume_l > capacity * int(fill_limit) / 100:
        out.append(Alarm(n, "overfill", f"{head}: перелив"))
    dead_mm, dead_l = _num(tank_cfg.get("dead_mm", 0)), _num(tank_cfg.get("dead_l", 0))
    if ((dead_mm > 0 and reading.level_mm is not None and reading.level_mm < dead_mm)
            or (dead_l > 0 and reading.volume_l is not None and reading.volume_l < dead_l)):
        out.append(Alarm(n, "empty", f"{head}: мёртвый остаток"))
    return out
