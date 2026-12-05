"""Резервуары за смену: начало, поступления, расход ТРК, конец (расчёт и факт), разница, вода. Без Qt.

Всё считается на лету из журналов (налив, tank_events) — тем же способом, что «Движение ГСМ»
(`reports/fuel_movement.py`), поэтому цифры совпадают. `None` в ячейке — «—» в окне и отчёте.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from ..tanks import sold_between, stock_at
from .calibration import Calibration

if TYPE_CHECKING:
    from ..controller import Journal
    from .journal import Measure, TankJournal

# порядок и подписи колонок/строк — общие для окна «Смена» и сменного отчёта
COLUMNS: list[tuple[str, str]] = [
    ("start", "На начало смены"), ("received", "Поступления за смену"), ("sold", "Расход ТРК"),
    ("calc", "На конец, расчёт"), ("fact", "На конец, факт"), ("diff", "Разница"), ("water", "Вода")]
ROWS: list[tuple[str, str]] = [
    ("level_mm", "Уровень, мм"), ("volume_l", "Объём, л"), ("density", "Плотность, кг/м³"),
    ("mass_kg", "Масса, кг"), ("temperature", "Температура, °C")]

_KG = Decimal("0.1")
_ZERO = Decimal(0)


@dataclass
class Column:
    level_mm: Decimal | None = None
    volume_l: Decimal | None = None
    density: Decimal | None = None
    mass_kg: Decimal | None = None
    temperature: Decimal | None = None


@dataclass
class TankShift:
    number: int
    fuel: str
    cols: dict[str, Column] = field(default_factory=dict)

    @property
    def item(self) -> str:
        """Пункт списка: «1 (АИ-95-К5)»."""
        return f"{self.number} ({self.fuel})"

    @property
    def title(self) -> str:
        """Подпись резервуара: «№ 1 (АИ-95-К5)»."""
        return f"№ {self.item}"


def _mass(volume: Decimal | None, density: Decimal | None) -> Decimal | None:
    """Масса, кг = объём × плотность / 1000, до 0,1 (HALF_UP); нет объёма или плотности — None."""
    if volume is None or density is None:
        return None
    return (volume * density / 1000).quantize(_KG, ROUND_HALF_UP)


def _water_l(m: "Measure | None", cal: Calibration | None) -> Decimal:
    """Вода замера, л: из замера; нет — по градуировке из мм; иначе 0."""
    if m is None:
        return _ZERO
    if m.water_l is not None:
        return m.water_l
    if m.water_mm is not None and cal is not None:
        return cal.volume(Decimal(m.water_mm))[0]
    return _ZERO


def _level(cal: Calibration | None, volume: Decimal | None, water_l: Decimal) -> Decimal | None:
    if cal is None or volume is None:
        return None
    return cal.level(volume + water_l)[0]


def _column(cal: Calibration | None, volume: Decimal | None, density: Decimal | None,
            temperature: Decimal | None, m: "Measure | None") -> Column:
    """Колонка остатка: объём, уровень по градуировке (+ вода замера `m`), плотность, температура, масса."""
    return Column(level_mm=_level(cal, volume, _water_l(m, cal)), volume_l=volume, density=density,
                  mass_kg=_mass(volume, density), temperature=temperature)


def _diff(fact: Decimal | None, calc: Decimal | None) -> Decimal | None:
    return None if fact is None or calc is None else fact - calc


def _tank_shift(raw: dict, config: dict, journal: "Journal", tj: "TankJournal", tech_names: set[str],
                start: datetime, end: datetime) -> TankShift:
    number = int(raw["number"])
    cal = Calibration.from_tank(raw)
    dens_start, temp_start = tj.quality_before(number, start)
    dens_end, temp_end = tj.quality_before(number, end)

    # начало
    opening = stock_at(config, journal, tj, tech_names, number, start)
    c_start = _column(cal, opening, dens_start, temp_start, tj.measure_before(number, start))

    # поступления: приёмы за (start, end], как в «Движении ГСМ»
    got = tj.receipts_between(number, start, end)
    income = sum((r.accepted_l for r in got), _ZERO)
    c_recv = Column(volume_l=income)
    if len(got) == 1:
        c_recv.density, c_recv.temperature = got[0].density, got[0].temperature
    if all(r.density is not None for r in got):
        c_recv.mass_kg = (sum((r.accepted_l * r.density for r in got), _ZERO) / 1000).quantize(_KG, ROUND_HALF_UP)

    # расход ТРК: налив ровно в start уже учтён в «на начало» — окно с start + 1 с
    outgo = sold_between(config, journal, tech_names, number, start + timedelta(seconds=1), end)
    c_sold = Column(volume_l=outgo, mass_kg=_mass(outgo, dens_start))

    # конец, расчёт
    calc = None if opening is None else opening + income - outgo
    c_calc = _column(cal, calc, dens_end, temp_end, tj.measure_before(number, end))

    # конец, факт — только если за смену был замер
    measures = tj.measures_between(number, start, end)
    last = measures[-1] if measures else None
    if last is None:
        c_fact, c_water = Column(), Column()
    else:
        if last.base:
            fact = stock_at(config, journal, tj, tech_names, number, end)
        else:
            # замер вручную на уровнемере второй очереди — не опорный: факт только от него
            later = tj.receipts_between(number, last.at, end)
            fact = (last.volume_l
                    - sold_between(config, journal, tech_names, number, last.at + timedelta(seconds=1), end)
                    + sum((r.accepted_l for r in later), _ZERO))
        if last.density is not None:
            dens, temp = last.density, last.temperature
        else:
            dens, temp = dens_end, temp_end
        c_fact = _column(cal, fact, dens, temp, last)
        water_l = last.water_l
        if water_l is None and last.water_mm is not None and cal is not None:
            water_l = cal.volume(Decimal(last.water_mm))[0]
        c_water = Column(level_mm=None if last.water_mm is None else Decimal(last.water_mm), volume_l=water_l)

    c_diff = Column(volume_l=_diff(c_fact.volume_l, c_calc.volume_l), mass_kg=_diff(c_fact.mass_kg, c_calc.mass_kg))
    cols = {"start": c_start, "received": c_recv, "sold": c_sold, "calc": c_calc, "fact": c_fact,
            "diff": c_diff, "water": c_water}
    return TankShift(number=number, fuel=str(raw.get("fuel") or ""), cols=cols)


def shift_tanks(config: dict, journal: "Journal", tj: "TankJournal", tech_names: set[str],
                start: datetime, end: datetime) -> list[TankShift]:
    """Резервуары за смену [start, end] по возрастанию номера. Исключения (испорченная запись) — наружу."""
    tanks = sorted(config.get("tanks") or [], key=lambda t: int(t["number"]))
    return [_tank_shift(t, config, journal, tj, tech_names, start, end) for t in tanks]
