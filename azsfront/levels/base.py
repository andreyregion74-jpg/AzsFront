"""Интерфейс драйвера уровнемера и сборка уровнемеров из config.json. Без Qt."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..controller import Journal
    from .journal import TankJournal

STUB_TEXT = "драйвер будет во второй очереди"
DEFAULT_POLL_S = 10.0
MATH_NAME = "математический"


@dataclass
class TankReading:
    tank: int
    at: datetime
    ok: bool = True
    text: str = ""
    level_mm: Decimal | None = None
    volume_l: Decimal | None = None        # объём топлива (остаток), без воды
    water_mm: Decimal | None = None
    water_l: Decimal | None = None
    density: Decimal | None = None
    temperature: Decimal | None = None
    mass_kg: Decimal | None = None
    out_of_table: bool = False


class LevelGauge(ABC):
    name: str
    poll_s: float
    tanks: list[int]

    def open(self) -> None:
        """Открыть связь (по умолчанию ничего не нужно)."""

    def close(self) -> None:
        """Закрыть связь."""

    @abstractmethod
    def read(self) -> list[TankReading]:
        """Показания по всем резервуарам уровнемера."""


class StubGauge(LevelGauge):
    """Заглушка драйвера второй очереди: по каждому резервуару «нет данных»."""

    def __init__(self, name: str, poll_s: float, tanks: list[int]):
        self.name, self.poll_s, self.tanks = name, poll_s, list(tanks)

    def read(self) -> list[TankReading]:
        now = datetime.now()
        return [TankReading(tank=n, at=now, ok=False, text=STUB_TEXT) for n in self.tanks]


def _tanks_of(g: dict) -> list[int]:
    return [int(x["tank"]) for x in g.get("tanks") or []]


def non_math_tanks(config: dict) -> dict[int, str]:
    """Резервуар → имя уровнемера для резервуаров на уровнемерах не типа math (остальные — на математическом)."""
    out: dict[int, str] = {}
    for g in config.get("levelgauges") or []:
        if g.get("type") != "math":
            for n in _tanks_of(g):
                out[n] = str(g.get("name") or g.get("type") or "")
    return out


def make_gauges(config: dict, journal: "Journal", tj: "TankJournal", tech_names: set[str]) -> list[LevelGauge]:
    """Veeder-Root — драйвер, другие типы (кроме math) — пока заглушки; остальные резервуары — один математический."""
    from .mathgauge import MathGauge
    from .veeder_root import VeederRootGauge
    gauges: list[LevelGauge] = []
    taken: set[int] = set()
    polls: list[float] = []
    for g in config.get("levelgauges") or []:
        if g.get("type") == "math":
            if g.get("poll_s") is not None:
                polls.append(float(g["poll_s"]))
            continue
        tanks = _tanks_of(g)
        taken.update(tanks)
        if g.get("type") == "veeder_root":
            gauges.append(VeederRootGauge(g))
            continue
        gauges.append(StubGauge(str(g.get("name") or g.get("type") or ""),
                                float(g.get("poll_s") or DEFAULT_POLL_S), tanks))
    rest = [int(t["number"]) for t in config.get("tanks") or [] if int(t["number"]) not in taken]
    if rest:
        gauges.append(MathGauge(config, journal, tj, tech_names, rest, min(polls) if polls else DEFAULT_POLL_S))
    return gauges
