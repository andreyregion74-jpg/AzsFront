"""Журнал резервуаров: замеры, приёмы топлива, блокировки (tank_events, tank_blocks) в общей базе журнала."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from ..controller import Journal

_K = Decimal(1000)


@dataclass
class Measure:
    tank: int
    at: datetime
    user: str
    volume_l: Decimal
    level_mm: int | None = None
    water_mm: int | None = None
    water_l: Decimal | None = None
    density: Decimal | None = None
    temperature: Decimal | None = None
    calc_l: Decimal | None = None
    diff_l: Decimal | None = None
    base: bool = True
    id: int | None = None


@dataclass
class Receipt:
    tank: int
    started_at: datetime
    at: datetime
    user: str
    accepted_l: Decimal
    doc_l: Decimal | None = None
    doc_density: Decimal | None = None
    doc_temperature: Decimal | None = None
    doc_mass_kg: Decimal | None = None
    before_id: int | None = None
    after_id: int | None = None
    sold_l: Decimal = Decimal(0)
    density: Decimal | None = None
    temperature: Decimal | None = None
    id: int | None = None


@dataclass
class BlockEvent:
    tank: int
    at: datetime
    user: str
    blocked: bool


def _ml(v: Decimal | None) -> int | None:
    """Литры -> целые мл (HALF_UP); так же кг -> г."""
    return None if v is None else int((v * _K).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _l(ml: int | None) -> Decimal | None:
    return None if ml is None else Decimal(ml) / _K


def _s(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


def _dec(text: str | None) -> Decimal | None:
    return Decimal(text) if text not in (None, "") else None


def _iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds")


_COLS = ("id, at, tank, kind, user, level_mm, water_mm, volume_ml, water_ml, density, temperature, calc_ml, diff_ml,"
         " base, started_at, doc_ml, doc_density, doc_temperature, doc_mass_g, before_id, after_id, sold_ml,"
         " accepted_ml")


def _measure(r: tuple) -> Measure:
    return Measure(id=r[0], at=datetime.fromisoformat(r[1]), tank=r[2], user=r[4] or "", level_mm=r[5],
                   water_mm=r[6], volume_l=_l(r[7]) or Decimal(0), water_l=_l(r[8]), density=_dec(r[9]),
                   temperature=_dec(r[10]), calc_l=_l(r[11]), diff_l=_l(r[12]), base=bool(r[13]))


def _receipt(r: tuple) -> Receipt:
    return Receipt(id=r[0], at=datetime.fromisoformat(r[1]), tank=r[2], user=r[4] or "",
                   started_at=datetime.fromisoformat(r[14]), accepted_l=_l(r[22]) or Decimal(0), doc_l=_l(r[15]),
                   doc_density=_dec(r[16]), doc_temperature=_dec(r[17]), doc_mass_kg=_l(r[18]), before_id=r[19],
                   after_id=r[20], sold_l=_l(r[21]) or Decimal(0), density=_dec(r[9]), temperature=_dec(r[10]))


def _event(r: tuple) -> Measure | Receipt | BlockEvent:
    if r[3] == "measure":
        return _measure(r)
    if r[3] == "receipt":
        return _receipt(r)
    return BlockEvent(tank=r[2], at=datetime.fromisoformat(r[1]), user=r[4] or "", blocked=r[3] == "block")


class TankJournal:
    def __init__(self, journal: Journal):
        self.db, self.lock = journal.db, journal.lock
        with self.lock:
            self.db.execute("""CREATE TABLE IF NOT EXISTS tank_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, tank INTEGER, kind TEXT, user TEXT, level_mm INTEGER,
                water_mm INTEGER, volume_ml INTEGER, water_ml INTEGER, density TEXT, temperature TEXT,
                calc_ml INTEGER, diff_ml INTEGER, base INTEGER, started_at TEXT, doc_ml INTEGER, doc_density TEXT,
                doc_temperature TEXT, doc_mass_g INTEGER, before_id INTEGER, after_id INTEGER, sold_ml INTEGER,
                accepted_ml INTEGER)""")
            self.db.execute("CREATE TABLE IF NOT EXISTS tank_blocks (tank INTEGER PRIMARY KEY, at TEXT, user TEXT)")
            self.db.commit()

    # --- запись ---
    def _ins_measure(self, m: Measure) -> int:
        return self.db.execute(
            "INSERT INTO tank_events (at, tank, kind, user, level_mm, water_mm, volume_ml, water_ml, density,"
            " temperature, calc_ml, diff_ml, base) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (_iso(m.at), m.tank, "measure", m.user, m.level_mm, m.water_mm, _ml(m.volume_l), _ml(m.water_l),
             _s(m.density), _s(m.temperature), _ml(m.calc_l), _ml(m.diff_l), int(m.base))).lastrowid

    def _ins_receipt(self, r: Receipt) -> int:
        return self.db.execute(
            "INSERT INTO tank_events (at, tank, kind, user, density, temperature, started_at, doc_ml,"
            " doc_density, doc_temperature, doc_mass_g, before_id, after_id, sold_ml, accepted_ml)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (_iso(r.at), r.tank, "receipt", r.user, _s(r.density), _s(r.temperature), _iso(r.started_at),
             _ml(r.doc_l), _s(r.doc_density), _s(r.doc_temperature), _ml(r.doc_mass_kg), r.before_id,
             r.after_id, _ml(r.sold_l), _ml(r.accepted_l))).lastrowid

    def add_measure(self, m: Measure) -> int:
        with self.lock:
            rid = self._ins_measure(m)
            self.db.commit()
            return rid

    def add_receipt(self, r: Receipt) -> int:
        with self.lock:
            rid = self._ins_receipt(r)
            self.db.commit()
            return rid

    def add_receipt_with_measures(self, r: Receipt, before: Measure | None, after: Measure | None) -> int:
        """Приём и его замеры «до» / «после» одной транзакцией; при ошибке не записывается ничего."""
        with self.lock:
            try:
                if before is not None:
                    r.before_id = before.id = self._ins_measure(before)
                if after is not None:
                    r.after_id = after.id = self._ins_measure(after)
                r.id = self._ins_receipt(r)
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
            return r.id

    # --- чтение ---
    def _measure_one(self, tank: int, where: str = "", args: tuple = ()) -> Measure | None:
        with self.lock:
            r = self.db.execute(f"SELECT {_COLS} FROM tank_events WHERE tank = ? AND kind = 'measure' {where}"
                                " ORDER BY at DESC, id DESC LIMIT 1", (tank, *args)).fetchone()
        return _measure(r) if r else None

    def last_base(self, tank: int) -> Measure | None:
        return self._measure_one(tank, "AND base = 1")

    def base_before(self, tank: int, at: datetime) -> Measure | None:
        """Последний базовый замер не позже момента `at`."""
        return self._measure_one(tank, "AND base = 1 AND at <= ?", (_iso(at),))

    def last_measure(self, tank: int) -> Measure | None:
        return self._measure_one(tank)

    def last_quality(self, tank: int) -> tuple[Decimal | None, Decimal | None]:
        """Плотность и температура из последнего замера или приёма, где плотность задана."""
        with self.lock:
            r = self.db.execute("SELECT density, temperature FROM tank_events WHERE tank = ? AND density IS NOT NULL"
                                " AND kind IN ('measure', 'receipt') ORDER BY at DESC, id DESC LIMIT 1",
                                (tank,)).fetchone()
        return (_dec(r[0]), _dec(r[1])) if r else (None, None)

    def quality_before(self, tank: int, at: datetime) -> tuple[Decimal | None, Decimal | None]:
        """Как last_quality, но только события с временем не позже `at`."""
        with self.lock:
            r = self.db.execute("SELECT density, temperature FROM tank_events WHERE tank = ? AND density IS NOT NULL"
                                " AND kind IN ('measure', 'receipt') AND at <= ? ORDER BY at DESC, id DESC LIMIT 1",
                                (tank, _iso(at))).fetchone()
        return (_dec(r[0]), _dec(r[1])) if r else (None, None)

    def measure_before(self, tank: int, at: datetime) -> Measure | None:
        """Последний замер (любой, не только базовый) не позже момента `at`."""
        return self._measure_one(tank, "AND at <= ?", (_iso(at),))

    def receipts_after(self, tank: int, since: datetime | None) -> list[Receipt]:
        """Приёмы без замера «после»; since — только позже этого времени (None — все)."""
        sql = f"SELECT {_COLS} FROM tank_events WHERE tank = ? AND kind = 'receipt' AND after_id IS NULL"
        args: list = [tank]
        if since is not None:
            sql += " AND at > ?"
            args.append(_iso(since))
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY at, id", args).fetchall()
        return [_receipt(r) for r in rows]

    def receipts_between(self, tank: int, start: datetime | None, end: datetime,
                         open_only: bool = False) -> list[Receipt]:
        """Приёмы с временем в (start, end] (start=None — без нижней границы); open_only — без замера «после»."""
        sql = f"SELECT {_COLS} FROM tank_events WHERE tank = ? AND kind = 'receipt' AND at <= ?"
        args: list = [tank, _iso(end)]
        if start is not None:
            sql += " AND at > ?"
            args.append(_iso(start))
        if open_only:
            sql += " AND after_id IS NULL"
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY at, id", args).fetchall()
        return [_receipt(r) for r in rows]

    def measures_between(self, tank: int, start: datetime, end: datetime) -> list[Measure]:
        """Замеры (любые) с временем в (start, end], по возрастанию."""
        with self.lock:
            rows = self.db.execute(f"SELECT {_COLS} FROM tank_events WHERE tank = ? AND kind = 'measure'"
                                   " AND at > ? AND at <= ? ORDER BY at, id", (tank, _iso(start), _iso(end))).fetchall()
        return [_measure(r) for r in rows]

    def events(self, tank: int, limit: int = 50) -> list[Measure | Receipt | BlockEvent]:
        """Замеры, приёмы и блокировки резервуара, новые сверху."""
        with self.lock:
            rows = self.db.execute(f"SELECT {_COLS} FROM tank_events WHERE tank = ? ORDER BY at DESC, id DESC"
                                   " LIMIT ?", (tank, limit)).fetchall()
        return [_event(r) for r in rows]

    # --- блокировки ---
    def block(self, tank: int, user: str, at: datetime | None = None) -> None:
        """Блокировка; уже заблокированный резервуар не меняется и второго события не пишет."""
        at = at or datetime.now()
        with self.lock:
            if self.db.execute("SELECT 1 FROM tank_blocks WHERE tank = ?", (tank,)).fetchone():
                return
            self.db.execute("INSERT INTO tank_blocks (tank, at, user) VALUES (?,?,?)", (tank, _iso(at), user))
            self.db.execute("INSERT INTO tank_events (at, tank, kind, user) VALUES (?,?,?,?)",
                            (_iso(at), tank, "block", user))
            self.db.commit()

    def unblock(self, tank: int, user: str, at: datetime | None = None) -> None:
        """Снятие блокировки; у незаблокированного резервуара ничего не пишет."""
        at = at or datetime.now()
        with self.lock:
            if not self.db.execute("SELECT 1 FROM tank_blocks WHERE tank = ?", (tank,)).fetchone():
                return
            self.db.execute("DELETE FROM tank_blocks WHERE tank = ?", (tank,))
            self.db.execute("INSERT INTO tank_events (at, tank, kind, user) VALUES (?,?,?,?)",
                            (_iso(at), tank, "unblock", user))
            self.db.commit()

    def blocked(self) -> set[int]:
        with self.lock:
            return {r[0] for r in self.db.execute("SELECT tank FROM tank_blocks")}
