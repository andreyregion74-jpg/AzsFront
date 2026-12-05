"""Служба смены: открытие и закрытие, проверки перед закрытием, кассир чеков (разделы 5–6 спецификации).

Не хранит `Station`: станция приходит аргументом каждого вызова; состояние смены — только в базе."""

from __future__ import annotations

from datetime import datetime
from typing import Callable

from ..controller import Journal
from .counters import NO_DATA, read_counters
from .journal import ShiftJournal
from .model import Shift

NOT_OPEN = "Смена не открыта"
OPS_TEXT = "Закрыть смену нельзя — идут операции: "
UNPRINTED_TEXT = "Есть ненапечатанные чеки — напечатайте или закройте без чека (Касса)"
NO_CASH_TEXT = "Не введено движение наличных денег"


def _no_data(rows) -> list[str]:
    return [NO_DATA.format(pump=r.pump, nozzle=r.nozzle) for r in rows if r.value is None]


class ShiftService:
    def __init__(self, journal: Journal, clock_now: Callable[[], datetime] = datetime.now):
        self.sj = ShiftJournal(journal)
        self.clock_now = clock_now
        self.opened_hooks: list[Callable[[Shift], None]] = []     # вызываются после открытия смены (защита часов)

    def _now(self) -> str:
        return self.clock_now().isoformat(timespec="seconds")

    def current(self) -> Shift | None:
        return self.sj.current()

    @property
    def is_open(self) -> bool:
        return self.sj.current() is not None

    def cashier(self) -> tuple[str, str] | None:
        """(ФИО, ИНН) старшего открытой смены — кассир чеков."""
        shift = self.sj.current()
        return (shift.opened_by, shift.opened_inn) if shift else None

    def open(self, station, by: str, inn: str, kassa_note: str = "") -> tuple[Shift, list[str]]:
        """Открыть смену и записать суммарники на начало. Второе значение — тексты «не передала данные»."""
        by, inn = by.strip(), inn.strip()
        if not by:
            raise ValueError("Укажите старшего смены")
        if inn and not (len(inn) == 12 and inn.isascii() and inn.isdigit()):
            raise ValueError("ИНН — 12 цифр")
        readings = read_counters(station)
        shift = self.sj.open(by, inn, self._now(), kassa_note)
        self.sj.set_counters(shift.id, "start", readings)
        for hook in self.opened_hooks:
            try:
                hook(shift)
            except Exception:  # noqa: BLE001 — сбой подписчика смену не отменяет
                pass
        return shift, _no_data(readings)

    def close_blockers(self, ops: list[str], unprinted: int, cfg) -> list[str]:
        """Что мешает закрыть смену: операции, ненапечатанные чеки, не введённое движение наличных."""
        out = []
        if ops:
            out.append(OPS_TEXT + ", ".join(ops))
        if unprinted:
            out.append(UNPRINTED_TEXT)
        shift = self.sj.current()
        if cfg["cash_required"] and shift is not None and self.sj.cash(shift.id) is None:
            out.append(NO_CASH_TEXT)
        return out

    def read_end(self, station) -> list[str]:
        """Суммарники на конец смены; тексты пистолетов без данных."""
        shift = self.sj.current()
        if shift is None:
            raise ValueError(NOT_OPEN)
        readings = read_counters(station)
        self.sj.set_counters(shift.id, "end", readings)
        return _no_data(readings)

    def cancel_end(self) -> None:
        """Закрытие прервано после `read_end` (ОТМЕНА на вопросе Z, Z не снялся): суммарники на конец стираются."""
        shift = self.sj.current()
        if shift is not None:
            self.sj.clear_end(shift.id)

    def close(self, z_done: bool, z_shift: int | None) -> Shift:
        shift = self.sj.current()
        if shift is None:
            raise ValueError(NOT_OPEN)
        return self.sj.close(shift.id, shift.opened_by, shift.opened_inn, self._now(), z_done, z_shift)

    def ensure_open_demo(self, station, by: str, inn: str) -> None:
        """Для `--demo` и автопроверок: открыть смену, если закрыта."""
        if not self.is_open:
            self.open(station, by, inn)
