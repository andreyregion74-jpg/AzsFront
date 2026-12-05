"""Резервуары: расчётный остаток (остаток на начало из config.json минус наливы журнала) и «к приёму».

Без Qt. Остаток — расчётный, не показание уровнемера.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from .ui.postmodel import fmt_liters, fmt_number

if TYPE_CHECKING:
    from .controller import Journal
    from .levels.journal import TankJournal

LOW_SHARE = Decimal("0.15")     # «мало» по умолчанию — 15 % ёмкости
SEGMENTS = 4
NO_MEASURE = "нет замера"


@dataclass
class Tank:
    number: int
    fuel: str
    capacity: Decimal
    volume: Decimal                 # остаток на начало (на момент since)
    since: datetime | None
    low: Decimal
    received: Decimal = Decimal(0)  # приёмы после since без замера «после»


@dataclass
class TankView:
    number: int
    fuel: str
    remaining: Decimal
    to_receive: Decimal
    level: float                    # доля 0..1 для полоски
    low: bool
    level_mm: Decimal | None = None
    water_mm: Decimal | None = None
    water_l: Decimal | None = None
    density: Decimal | None = None
    temperature: Decimal | None = None
    mass_kg: Decimal | None = None
    at: datetime | None = None      # время показаний
    offline: bool = False
    blocked: bool = False
    alarms: tuple[str, ...] = ()    # тексты тревог
    dead: bool = False              # среди тревог — мёртвый остаток (плашка серая, не красная)
    no_measure: bool = False        # математический уровнемер, остаток неизвестен: нужен замер


def _unknown_stock(t) -> bool:
    """Остаток неизвестен (резервуар создан переводом старого файла): не показывается и не считается."""
    return isinstance(t, dict) and "volume" in t and t["volume"] is None


def has_stock(config: dict, tj: "TankJournal | None" = None) -> bool:
    """Есть резервуар с известным остатком (в конфиге или по замеру) — полоса резервуаров нужна."""
    return any(not _unknown_stock(t) or (tj is not None and tj.last_base(int(t["number"])) is not None)
               for t in config.get("tanks") or [])


def _config_point(t: dict) -> tuple[Decimal | None, datetime | None]:
    """Точка отсчёта из конфига: (остаток или None, если неизвестен; since или None)."""
    since_text = t.get("since")
    since = datetime.fromisoformat(since_text) if since_text else None
    return (None if _unknown_stock(t) else Decimal(str(t["volume"]))), since


def _origin(volume: Decimal | None, since: datetime | None, base) -> tuple[Decimal | None, datetime | None]:
    """Выбор точки отсчёта: базовый замер заменяет точку конфига, если конфиг неизвестен, без since или не новее."""
    if base is not None and (volume is None or since is None or base.at >= since):
        return base.volume_l, base.at
    return volume, since


def load_tanks(config: dict, tj: "TankJournal | None" = None) -> list[Tank]:
    """Точка отсчёта — поздняя из (volume@since конфига; последний базовый замер); плюс приёмы после неё."""
    tanks = []
    for t in config.get("tanks") or []:
        number = int(t["number"])
        base = tj.last_base(number) if tj is not None else None
        if _unknown_stock(t) and base is None:
            continue
        capacity = Decimal(str(t["capacity"]))
        low = t.get("low")
        volume, since = _origin(*_config_point(t), base)
        received = sum((r.accepted_l for r in tj.receipts_after(number, since)), Decimal(0)) if tj else Decimal(0)
        tanks.append(Tank(
            number=number, fuel=str(t["fuel"]), capacity=capacity, volume=volume, since=since,
            low=Decimal(str(low)) if low is not None else capacity * LOW_SHARE, received=received))
    return tanks


def tank_for(pump: int, nozzle: int, fuel: str, config: dict, tanks: list[Tank]) -> Tank | None:
    """Ёмкость пистолета: явный "tank" в config, иначе единственная ёмкость с тем же топливом, иначе None.

    Явная привязка ищется в обоих форматах: старом / собранном `runtime` (`lines[].nozzles[]` с `pump`) и новом
    сыром (`pumps[].nozzles[]`) — сырой и собранный конфиг дают одну и ту же ёмкость."""
    found = [nz.get("tank") for line in config.get("lines") or [] for nz in line.get("nozzles") or []
             if nz.get("pump") == pump and nz.get("number") == nozzle]
    found += [nz.get("tank") for p in config.get("pumps") or [] if p.get("number") == pump
              for nz in p.get("nozzles") or [] if nz.get("number") == nozzle]
    for tank in found:
        if tank is not None:
            return next((t for t in tanks if t.number == int(tank)), None)
    same = [t for t in tanks if t.fuel == fuel]
    return same[0] if len(same) == 1 else None


def _sold(config: dict, journal: "Journal", tech_names: set[str], tanks: list[Tank], start: datetime | None,
          end: datetime, mine: list[Tank], owners: dict, sold: dict[int, Decimal]) -> None:
    for pump, nozzle, fuel, payment, volume, count in journal.volume_groups(start or datetime.min, end):
        if payment in tech_names:
            continue
        key = (pump, nozzle, fuel)
        if key not in owners:
            owners[key] = tank_for(pump, nozzle, fuel, config, tanks)
        owner = owners[key]
        if owner is None or all(owner is not t for t in mine):
            continue
        try:
            sold[owner.number] += Decimal(str(volume)) * count
        except ArithmeticError:
            continue


def tank_views(config: dict, journal: "Journal", tech_names: set[str], fill_limit: int,
               tj: "TankJournal | None" = None) -> list[TankView]:
    tanks = load_tanks(config, tj)
    if not tanks:
        return []
    sold = {t.number: Decimal(0) for t in tanks}
    owners: dict[tuple, Tank | None] = {}           # (ТРК, пистолет, топливо) -> ёмкость: tank_for один раз
    for since in {t.since for t in tanks}:          # один сгруппированный запрос на каждое «since»
        mine = [t for t in tanks if t.since == since]
        _sold(config, journal, tech_names, tanks, since, datetime.max, mine, owners, sold)
    views = []
    for t in tanks:
        remaining = t.volume - sold[t.number] + t.received
        to_receive = max(Decimal(0), t.capacity * fill_limit / 100 - remaining)
        level = float(remaining / t.capacity) if t.capacity > 0 else 0.0
        views.append(TankView(t.number, t.fuel, remaining, to_receive, min(1.0, max(0.0, level)),
                              remaining < t.low))
    return views


def sold_between(config: dict, journal: "Journal", tech_names: set[str], tank: int, start: datetime,
                 end: datetime) -> Decimal:
    """Налито из резервуара за интервал (для приёма): без технологического отпуска."""
    # остаток не важен (только привязка пистолетов к ёмкости): неизвестный объём считаем нулём
    known = {**config, "tanks": [{**t, "volume": t.get("volume") or 0} for t in config.get("tanks") or []]}
    tanks = load_tanks(known)
    target = next((t for t in tanks if t.number == tank), None)
    if target is None:
        return Decimal(0)
    sold = {t.number: Decimal(0) for t in tanks}
    _sold(config, journal, tech_names, tanks, start, end, [target], {}, sold)
    return sold[tank]


def stock_at(config: dict, journal: "Journal", tj: "TankJournal", tech_names: set[str], tank: int,
             at: datetime) -> Decimal | None:
    """Расчётный остаток резервуара на момент `at`; None — нет точки отсчёта (или нет такого резервуара).

    Точка отсчёта — как в load_tanks, но «на момент»: точка конфига годится, если остаток известен и since пуст
    или не позже `at`; базовый замер берётся не позже `at`. Далее + приёмы без замера «после» − наливы (без техотпуска)."""
    raw = next((t for t in config.get("tanks") or [] if int(t["number"]) == tank), None)
    if raw is None:
        return None
    volume, since = _config_point(raw)
    if volume is not None and since is not None and since > at:
        volume, since = None, None
    volume, since = _origin(volume, since, tj.base_before(tank, at))
    if volume is None:
        return None
    # привязка пистолетов к ёмкостям — как в sold_between (остаток не важен, неизвестный считаем нулём)
    known = {**config, "tanks": [{**t, "volume": t.get("volume") or 0} for t in config.get("tanks") or []]}
    tanks = load_tanks(known)
    target = next((t for t in tanks if t.number == tank), None)
    if target is None:
        return None
    sold = {t.number: Decimal(0) for t in tanks}
    _sold(config, journal, tech_names, tanks, since, at, [target], {}, sold)
    received = sum((r.accepted_l for r in tj.receipts_between(tank, since, at, open_only=True)), Decimal(0))
    return volume - sold[tank] + received


def _bar(level: float) -> str:
    # 4 деления, округление вверх; пустым остаётся уровень ниже 0,125 (первое деление включается с 1/8)
    n = 0 if level < 0.125 else min(SEGMENTS, math.ceil(level * SEGMENTS))
    return "▮" * n + "▯" * (SEGMENTS - n)


def tank_chip_text(v: TankView, short: bool = False) -> str:
    """Текст плашки; `short` (крупный шрифт) — без «к приёму», оно уходит в подсказку."""
    if v.offline:
        return f"{v.number} · {v.fuel} · нет связи"
    if v.no_measure:
        return f"{v.number} · {v.fuel} · {NO_MEASURE}"
    head =f"{v.number} · {v.fuel} · {_bar(v.level)} {fmt_whole_liters(v.remaining)} л"
    return head if short else f"{head} · к приёму {fmt_whole_liters(v.to_receive)} л"


def tank_chip_lines(v: TankView, short: bool = False) -> tuple[str, str]:
    """Две строки блока в полосе: «1 · АИ-92» и «6 500 л · к приёму 3 000 л» (полоска уровня рисуется окном);
    `short` (крупный шрифт) — без «к приёму»; без связи — вторая строка «нет связи», без замера — «нет замера»."""
    head = f"{v.number} · {v.fuel}"
    if v.offline:
        return head, "нет связи"
    if v.no_measure:
        return head, NO_MEASURE
    stock = f"{fmt_whole_liters(v.remaining)} л"
    return head, stock if short else f"{stock} · к приёму {fmt_whole_liters(v.to_receive)} л"


def tank_level_text(v: TankView) -> str:
    """«1 234 мм» — уровень по уровнемеру или градуировке; неизвестен или нет связи — пусто."""
    if v.offline or v.level_mm is None:
        return ""
    return f"{fmt_number(v.level_mm, 0)} мм"


def tank_tip(v: TankView) -> str:
    """Полная подсказка: текст плашки и известные величины."""
    lines = [tank_chip_text(v)]
    if v.level_mm is not None:
        lines.append(f"Уровень {fmt_number(v.level_mm, 0)} мм")
    if v.water_mm is not None:
        lines.append(f"Вода {fmt_number(v.water_mm, 0)} мм" + (f" ({fmt_whole_liters(v.water_l)} л)" if v.water_l is not None else ""))
    if v.density is not None:
        lines.append(f"Плотность {fmt_number(v.density, 1)} кг/м³")
    if v.temperature is not None:
        lines.append(f"Температура {fmt_number(v.temperature, 1)} °C")
    if v.mass_kg is not None:
        lines.append(f"Масса {fmt_number(v.mass_kg, 1)} кг")
    if v.at is not None:
        lines.append(f"Показания {v.at:%H:%M:%S}")
    lines.extend(v.alarms)
    if v.blocked:
        lines.append("Заблокирован")
    return "\n".join(lines)


def fmt_whole_liters(x: Decimal) -> str:
    """Целые литры с пробелом в тысячах (6 485): плашки резервуаров и сообщения."""
    return fmt_liters(x.quantize(Decimal(1), rounding=ROUND_HALF_UP))[:-3]
