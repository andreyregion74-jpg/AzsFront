"""Журнал смен: таблицы shifts, shift_counters, shift_cash, price_changes в общей базе журнала наливов."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal

from ..controller import Journal
from .model import CLOSED, NONE, OPEN, TRK, CashMovement, CounterReading, Shift

_SHIFT_COLS = ("id, number, state, opened_at, opened_by, opened_inn, closed_at, closed_by, closed_inn, z_done,"
               " z_shift, report_path, kassa_note")
_CASH_FIELDS = ("accepted_from_prev", "extra", "cash_in", "to_bank", "to_office")


def _dec(text: str | None) -> Decimal | None:
    return Decimal(text) if text not in (None, "") else None


def _shift(r: tuple) -> Shift:
    return Shift(id=r[0], number=r[1], state=r[2], opened_at=r[3] or "", opened_by=r[4] or "", opened_inn=r[5] or "",
                 closed_at=r[6] or "", closed_by=r[7] or "", closed_inn=r[8] or "", z_done=bool(r[9]),
                 z_shift=r[10], report_path=r[11] or "", kassa_note=r[12] or "")


class ShiftJournal:
    def __init__(self, journal: Journal):
        self.db, self.lock = journal.db, journal.lock
        with self.lock:
            self.db.execute("""CREATE TABLE IF NOT EXISTS shifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, number INTEGER, state TEXT, opened_at TEXT, opened_by TEXT,
                opened_inn TEXT, closed_at TEXT, closed_by TEXT, closed_inn TEXT, z_done INTEGER DEFAULT 0,
                z_shift INTEGER, report_path TEXT DEFAULT '', kassa_note TEXT DEFAULT '')""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS shift_counters (
                shift_id INTEGER, pump INTEGER, nozzle INTEGER, fuel TEXT, start TEXT, "end" TEXT,
                start_source TEXT, end_source TEXT, PRIMARY KEY (shift_id, pump, nozzle))""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS shift_cash (
                shift_id INTEGER PRIMARY KEY, accepted_from_prev TEXT, extra TEXT, cash_in TEXT, to_bank TEXT,
                to_office TEXT, saved_at TEXT)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS price_changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, fuel TEXT, old_price TEXT, new_price TEXT, "by" TEXT,
                sent TEXT)""")
            self.db.commit()

    # --- смены ---
    def _one(self, where: str, args: tuple = ()) -> Shift | None:
        with self.lock:
            r = self.db.execute(f"SELECT {_SHIFT_COLS} FROM shifts {where} LIMIT 1", args).fetchone()
        return _shift(r) if r else None

    def current(self) -> Shift | None:
        return self._one("WHERE state = ? ORDER BY id DESC", (OPEN,))

    def last_closed(self) -> Shift | None:
        return self._one("WHERE state = ? ORDER BY id DESC", (CLOSED,))

    def get(self, sid: int) -> Shift:
        s = self._one("WHERE id = ?", (sid,))
        if s is None:
            raise KeyError(sid)
        return s

    def all(self) -> list[Shift]:
        with self.lock:
            rows = self.db.execute(f"SELECT {_SHIFT_COLS} FROM shifts ORDER BY id DESC").fetchall()
        return [_shift(r) for r in rows]

    def open(self, by: str, inn: str, at: str, kassa_note: str = "") -> Shift:
        with self.lock:
            if self.db.execute("SELECT 1 FROM shifts WHERE state = ?", (OPEN,)).fetchone():
                raise ValueError("Смена уже открыта")
            number = (self.db.execute("SELECT MAX(number) FROM shifts").fetchone()[0] or 0) + 1
            last = self.db.execute("SELECT MAX(closed_at) FROM shifts WHERE state = ?", (CLOSED,)).fetchone()[0]
            if last and at <= last:                 # границы — до секунды: налив секунды закрытия — только в прошлой
                at = (datetime.fromisoformat(last) + timedelta(seconds=1)).isoformat(timespec="seconds")
            cur = self.db.execute(
                "INSERT INTO shifts (number, state, opened_at, opened_by, opened_inn, kassa_note) VALUES (?,?,?,?,?,?)",
                (number, OPEN, at, by, inn, kassa_note))
            self.db.commit()
            sid = cur.lastrowid
        return self.get(sid)

    def close(self, sid: int, by: str, inn: str, at: str, z_done: bool, z_shift: int | None) -> Shift:
        with self.lock:
            self.db.execute("UPDATE shifts SET state = ?, closed_at = ?, closed_by = ?, closed_inn = ?, z_done = ?,"
                            " z_shift = ? WHERE id = ?", (CLOSED, at, by, inn, int(z_done), z_shift, sid))
            self.db.commit()
        return self.get(sid)

    def set_report(self, sid: int, path: str) -> None:
        with self.lock:
            self.db.execute("UPDATE shifts SET report_path = ? WHERE id = ?", (path, sid))
            self.db.commit()

    def set_kassa_note(self, sid: int, text: str) -> None:
        """Текст ошибки открытия смены ККТ (смена программы при этом открыта)."""
        with self.lock:
            self.db.execute("UPDATE shifts SET kassa_note = ? WHERE id = ?", (text, sid))
            self.db.commit()

    # --- суммарники ---
    def set_counters(self, sid: int, which: str, rows: list[CounterReading]) -> None:
        if which not in ("start", "end"):
            raise ValueError(which)
        col, src = ('"end"', "end_source") if which == "end" else ("start", "start_source")
        with self.lock:
            for r in rows:
                value = str(r.value) if r.value is not None else ""
                source = TRK if r.value is not None else NONE
                have = self.db.execute("SELECT 1 FROM shift_counters WHERE shift_id = ? AND pump = ? AND nozzle = ?",
                                       (sid, r.pump, r.nozzle)).fetchone()
                if have:
                    self.db.execute(f"UPDATE shift_counters SET fuel = ?, {col} = ?, {src} = ? WHERE shift_id = ?"
                                    " AND pump = ? AND nozzle = ?", (r.fuel, value, source, sid, r.pump, r.nozzle))
                else:
                    self.db.execute(f"INSERT INTO shift_counters (shift_id, pump, nozzle, fuel, {col}, {src})"
                                    " VALUES (?,?,?,?,?,?)", (sid, r.pump, r.nozzle, r.fuel, value, source))
            self.db.commit()

    def clear_end(self, sid: int) -> None:
        """Стереть суммарники на конец (закрытие прервано после их чтения): открытая смена не выглядит сверенной."""
        with self.lock:
            self.db.execute('UPDATE shift_counters SET "end" = ?, end_source = ? WHERE shift_id = ?', ("", NONE, sid))
            self.db.commit()

    def counters(self, sid: int) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                'SELECT pump, nozzle, fuel, start, "end", start_source, end_source FROM shift_counters'
                " WHERE shift_id = ? ORDER BY pump, nozzle", (sid,)).fetchall()
        return [{"pump": r[0], "nozzle": r[1], "fuel": r[2], "start": _dec(r[3]), "end": _dec(r[4]),
                 "start_source": r[5] or NONE, "end_source": r[6] or NONE} for r in rows]

    # --- наличные ---
    def save_cash(self, sid: int, cash: CashMovement) -> None:
        vals = [str(getattr(cash, f)) for f in _CASH_FIELDS]
        with self.lock:
            self.db.execute(f"INSERT OR REPLACE INTO shift_cash (shift_id, {', '.join(_CASH_FIELDS)}, saved_at)"
                            " VALUES (?,?,?,?,?,?,?)", (sid, *vals, cash.saved_at))
            self.db.commit()

    def cash(self, sid: int) -> CashMovement | None:
        with self.lock:
            r = self.db.execute(f"SELECT {', '.join(_CASH_FIELDS)}, saved_at FROM shift_cash WHERE shift_id = ?",
                                (sid,)).fetchone()
        if r is None:
            return None
        return CashMovement(**{f: _dec(v) or Decimal(0) for f, v in zip(_CASH_FIELDS, r)}, saved_at=r[-1] or "")

    # --- цены ---
    def add_price_change(self, at: str, fuel: str, old: Decimal, new: Decimal, by: str, sent: dict) -> int:
        with self.lock:
            cur = self.db.execute('INSERT INTO price_changes (at, fuel, old_price, new_price, "by", sent)'
                                  " VALUES (?,?,?,?,?,?)",
                                  (at, fuel, str(old), str(new), by, json.dumps(sent, ensure_ascii=False)))
            self.db.commit()
            return cur.lastrowid

    def set_price_sent(self, rid: int, sent: dict) -> None:
        with self.lock:
            self.db.execute("UPDATE price_changes SET sent = ? WHERE id = ?",
                            (json.dumps(sent, ensure_ascii=False), rid))
            self.db.commit()

    def price_changes(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute('SELECT id, at, fuel, old_price, new_price, "by", sent FROM price_changes'
                                   " ORDER BY id").fetchall()
        return [{"id": r[0], "at": r[1], "fuel": r[2], "old_price": _dec(r[3]), "new_price": _dec(r[4]),
                 "by": r[5], "sent": json.loads(r[6]) if r[6] else {"ok": [], "failed": []}} for r in rows]


def fills_of(journal: Journal, shift: Shift, now: str) -> list[dict]:
    """Наливы смены: finished в [opened_at, closed_at], у открытой — до now."""
    return journal.between(datetime.fromisoformat(shift.opened_at), datetime.fromisoformat(shift.closed_at or now))
