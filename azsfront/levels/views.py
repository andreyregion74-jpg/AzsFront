"""Плашки резервуаров по показаниям уровнемера. Без Qt."""

from __future__ import annotations

from decimal import Decimal

from ..tanks import LOW_SHARE, TankView
from .alarms import Alarm
from .base import TankReading, non_math_tanks


def views_from_readings(config: dict, readings: dict[int, TankReading], alarms: list[Alarm], blocked: set[int],
                        fill_limit: int) -> list[TankView]:
    """По одной плашке на резервуар из `config["tanks"]`, у которого есть показание (порядок конфига).
    Резервуар математического уровнемера без показания (остаток неизвестен) — плашка «нет замера»."""
    views: list[TankView] = []
    special = non_math_tanks(config)
    for t in config.get("tanks") or []:
        n = int(t["number"])
        r = readings.get(n)
        if r is None:
            if n not in special:
                views.append(TankView(n, str(t["fuel"]), Decimal(0), Decimal(0), 0.0, False, blocked=n in blocked,
                                      no_measure=True))
            continue
        capacity = Decimal(str(t["capacity"]))
        low = Decimal(str(t["low"])) if t.get("low") is not None else capacity * LOW_SHARE
        known = r.ok and r.volume_l is not None
        remaining = r.volume_l if known else Decimal(0)
        to_receive = max(Decimal(0), capacity * fill_limit / 100 - remaining) if known else Decimal(0)
        level = float(remaining / capacity) if capacity > 0 else 0.0
        views.append(TankView(
            n, str(t["fuel"]), remaining, to_receive, min(1.0, max(0.0, level)), known and remaining < low,
            level_mm=r.level_mm, water_mm=r.water_mm, water_l=r.water_l, density=r.density,
            temperature=r.temperature, mass_kg=r.mass_kg, at=r.at, offline=not r.ok, blocked=n in blocked,
            alarms=tuple(a.text for a in alarms if a.tank == n and a.kind != "offline"),
            dead=any(a.tank == n and a.kind == "empty" for a in alarms)))
    return views
