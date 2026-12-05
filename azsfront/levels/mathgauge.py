"""Математический уровнемер: уровень и массу считает по расчётному остатку и градуировке. Без Qt."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from ..tanks import tank_views
from .base import DEFAULT_POLL_S, MATH_NAME, LevelGauge, TankReading
from .calibration import Calibration

if TYPE_CHECKING:
    from ..controller import Journal
    from .journal import TankJournal

_KG = Decimal("0.1")


class MathGauge(LevelGauge):
    def __init__(self, config: dict, journal: "Journal", tj: "TankJournal", tech_names: set[str],
                 tanks: list[int], poll_s: float = DEFAULT_POLL_S):
        self.name, self.poll_s, self.tanks = MATH_NAME, poll_s, list(tanks)
        self.config, self.journal, self.tj, self.tech_names = config, journal, tj, tech_names

    def read(self) -> list[TankReading]:
        now = datetime.now()
        views = {v.number: v for v in tank_views(self.config, self.journal, self.tech_names, 100, self.tj)}
        cfg = {int(t["number"]): t for t in self.config.get("tanks") or []}
        out = []
        for n in self.tanks:
            v = views.get(n)
            if v is None:                       # остаток неизвестен — показаний нет
                continue
            cal = Calibration.from_tank(cfg[n]) if n in cfg else None
            m = self.tj.last_measure(n)
            water_mm = Decimal(m.water_mm) if m is not None and m.water_mm is not None else None
            water_l = m.water_l if m is not None else None
            if water_l is None and water_mm is not None and cal is not None:
                water_l = cal.volume(water_mm)[0]
            density, temperature = self.tj.last_quality(n)
            r = TankReading(tank=n, at=now, volume_l=v.remaining, water_mm=water_mm, water_l=water_l,
                            density=density, temperature=temperature)
            if cal is not None:
                r.level_mm, r.out_of_table = cal.level(v.remaining + (water_l or Decimal(0)))
            if density is not None:
                r.mass_kg = (v.remaining * density / 1000).quantize(_KG, ROUND_HALF_UP)
            out.append(r)
        return out
