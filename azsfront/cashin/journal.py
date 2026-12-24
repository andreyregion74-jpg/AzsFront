"""Журнал купюр: таблицы в базе журнала наливов. Переживает перезапуск; строки не удаляются.

Состояния купюры: stacking — послана в кассету, исход неизвестен; credited — в кассете, зачтена; returned — у клиента;
disputed — могла уйти в кассету, решает человек; dismissed — человек решил не зачислять.
Итог сеанса всегда равен сумме его зачтённых купюр."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from ..controller import Journal
from .model import BillType

STACKING, CREDITED, RETURNED, DISPUTED, DISMISSED = "stacking", "credited", "returned", "disputed", "dismissed"
OPEN, FINISHED, INTERRUPTED = "open", "finished", "interrupted"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class CashInJournal:
    def __init__(self, journal: Journal):
        self.db, self.lock = journal.db, journal.lock
        with self.lock, self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS cashin_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, finished TEXT, purpose TEXT, limit_amount TEXT,
                total TEXT, state TEXT, fill_id INTEGER)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS cashin_bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, created TEXT, bill_type INTEGER, amount TEXT,
                currency TEXT, state TEXT, reason TEXT, decided_at TEXT, decided_by TEXT, device_serial TEXT)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS cashin_cassette (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, who TEXT, bills INTEGER, last_bill INTEGER)""")

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            cur = self.db.execute(sql, args)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            for k in ("amount", "total", "limit_amount"):
                if k in r:
                    r[k] = Decimal(r[k] or 0)
        return rows

    # ---------- сеансы ----------

    def open_session(self, limit: Decimal, purpose: str) -> int:
        with self.lock, self.db:
            return self.db.execute("INSERT INTO cashin_sessions (started, purpose, limit_amount, total, state)"
                                   " VALUES (?,?,?,'0',?)", (_now(), purpose, str(limit), OPEN)).lastrowid

    def close_session(self, sid: int, state: str = FINISHED) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE cashin_sessions SET state = ?, finished = ? WHERE id = ? AND state = ?",
                            (state, _now(), sid, OPEN))

    def interrupt_open(self) -> None:
        """Сеансы, открытые при падении программы."""
        with self.lock, self.db:
            self.db.execute("UPDATE cashin_sessions SET state = ?, finished = ? WHERE state = ?",
                            (INTERRUPTED, _now(), OPEN))

    def session(self, sid: int) -> dict:
        return self._rows("SELECT * FROM cashin_sessions WHERE id = ?", (sid,))[0]

    # ---------- купюры ----------

    def _add(self, sid: int | None, bill: BillType | None, state: str, reason: str, serial: str) -> int:
        with self.lock, self.db:
            return self.db.execute(
                "INSERT INTO cashin_bills (session_id, created, bill_type, amount, currency, state, reason,"
                " device_serial) VALUES (?,?,?,?,?,?,?,?)",
                (sid, _now(), bill.index if bill else None, str(bill.amount) if bill else "0",
                 bill.currency if bill else "", state, reason, serial)).lastrowid

    def stacking(self, sid: int, bill: BillType, serial: str = "") -> int:
        """Записать до команды «в кассету»."""
        return self._add(sid, bill, STACKING, "", serial)

    def add_returned(self, sid: int | None, bill: BillType | None, reason: str, serial: str = "") -> int:
        return self._add(sid, bill, RETURNED, reason, serial)

    def add_disputed(self, sid: int | None, bill: BillType | None, reason: str, serial: str = "") -> int:
        return self._add(sid, bill, DISPUTED, reason, serial)

    def _move(self, bid: int, old: str, new: str, reason: str = "", who: str = "") -> bool:
        """Сменить состояние и пересчитать итог сеанса одной транзакцией; False — купюра уже не в `old`."""
        with self.lock, self.db:
            cur = self.db.execute(
                "UPDATE cashin_bills SET state = ?, reason = CASE WHEN ? = '' THEN reason ELSE ? END, decided_at = ?,"
                " decided_by = ? WHERE id = ? AND state = ?", (new, reason, reason, _now(), who, bid, old))
            if cur.rowcount != 1:
                return False
            sid = self.db.execute("SELECT session_id FROM cashin_bills WHERE id = ?", (bid,)).fetchone()[0]
            amounts = self.db.execute("SELECT amount FROM cashin_bills WHERE session_id = ? AND state = ?",
                                      (sid, CREDITED)).fetchall()
            self.db.execute("UPDATE cashin_sessions SET total = ? WHERE id = ?",
                            (str(sum((Decimal(a) for a, in amounts), Decimal(0))), sid))
            return True

    def credit(self, bid: int) -> bool:
        return self._move(bid, STACKING, CREDITED)

    def returned(self, bid: int, reason: str = "") -> bool:
        return self._move(bid, STACKING, RETURNED, reason)

    def dispute(self, bid: int, reason: str) -> bool:
        return self._move(bid, STACKING, DISPUTED, reason)

    def dispute_older(self, bid: int) -> None:
        """Незавершённой бывает одна купюра; если в базе их больше — все, кроме последней, спорные."""
        with self.lock, self.db:
            self.db.execute("UPDATE cashin_bills SET state = ?, reason = ? WHERE state = ? AND id < ?",
                            (DISPUTED, "осталась незавершённой", STACKING, bid))

    def resolve(self, bid: int, credit: bool, who: str) -> bool:
        """Решение человека по спорной купюре — один раз."""
        return self._move(bid, DISPUTED, CREDITED if credit else DISMISSED, who=who)

    def pending(self) -> dict | None:
        rows = self._rows("SELECT * FROM cashin_bills WHERE state = ? ORDER BY id DESC LIMIT 1", (STACKING,))
        return rows[0] if rows else None

    def last_bill(self) -> dict | None:
        """Последняя купюра, которая ушла или могла уйти в кассету."""
        rows = self._rows("SELECT * FROM cashin_bills WHERE state != ? ORDER BY id DESC LIMIT 1", (RETURNED,))
        return rows[0] if rows else None

    def bills(self, limit: int = 50) -> list[dict]:
        return self._rows("SELECT * FROM cashin_bills ORDER BY id DESC LIMIT ?", (limit,))[::-1]

    def disputed(self) -> list[dict]:
        return self._rows("SELECT * FROM cashin_bills WHERE state = ? ORDER BY id", (DISPUTED,))

    # ---------- кассета ----------

    def cassette_count(self) -> int:
        with self.lock:
            last = self.db.execute("SELECT COALESCE(MAX(last_bill), 0) FROM cashin_cassette").fetchone()[0]
            return self.db.execute(
                "SELECT COUNT(*) FROM cashin_bills WHERE id > ? AND state IN (?,?)",
                (last, CREDITED, DISPUTED)).fetchone()[0]

    def reset_cassette(self, who: str) -> None:
        count = self.cassette_count()
        with self.lock, self.db:
            last = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM cashin_bills").fetchone()[0]
            self.db.execute("INSERT INTO cashin_cassette (at, who, bills, last_bill) VALUES (?,?,?,?)",
                            (_now(), who, count, last))
