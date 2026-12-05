"""Журнал чеков: таблица `receipts` в базе журнала наливов. Переживает перезапуск программы.

Состояния: choice — ждёт выбора ЧЕК / БЕЗ ЧЕКА; pending — отправлен в кассу; printed — напечатан; error — не
напечатан (повторить или закрыть без чека); no_receipt — закрыт без чека."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal

from ..controller import Journal
from .model import KassaError, Receipt, ReceiptResult

CHOICE, PENDING, PRINTED, ERROR, NO_RECEIPT = "choice", "pending", "printed", "error", "no_receipt"
UNFINISHED = (CHOICE, PENDING, ERROR)
RESTART_TEXT = ("программа перезапущена во время печати — проверьте последний чек на кассе и повторите при "
                "необходимости")


class ReceiptJournal:
    def __init__(self, journal: Journal):
        self.db, self.lock = journal.db, journal.lock
        with self.lock:
            self.db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, fill_id INTEGER, created TEXT, pump INTEGER, kind TEXT,
                state TEXT, payment TEXT, amount TEXT, data TEXT, fd INTEGER, fp TEXT, shift INTEGER,
                number INTEGER, printed_at TEXT, error_code TEXT, error_text TEXT, decided_by TEXT)""")
            self.db.commit()

    def add(self, fill_id: int | None, pump: int | None, payment: str, amount: Decimal, state: str,
            receipt: Receipt | None = None, error: KassaError | None = None, decided_by: str = "") -> int:
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO receipts (fill_id, created, pump, kind, state, payment, amount, data, error_code,"
                " error_text, decided_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (fill_id, datetime.now().isoformat(timespec="seconds"), pump,
                 receipt.kind.value if receipt else "sell", state, payment, str(amount),
                 json.dumps(receipt.to_dict(), ensure_ascii=False) if receipt else None,
                 error.code if error else "", error.text if error else "", decided_by))
            self.db.commit()
            return cur.lastrowid

    def set_state(self, rid: int, state: str, *, receipt: Receipt | None = None, result: ReceiptResult | None = None,
                  error: KassaError | None = None, decided_by: str = "") -> None:
        sets = {"state": state, "error_code": error.code if error else "", "error_text": error.text if error else ""}
        if receipt is not None:
            sets["data"] = json.dumps(receipt.to_dict(), ensure_ascii=False)
        if result is not None:
            sets.update(fd=result.fd, fp=result.fp, shift=result.shift, number=result.number, printed_at=result.at)
        if decided_by:
            sets["decided_by"] = decided_by
        with self.lock:
            self.db.execute(f"UPDATE receipts SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                            (*sets.values(), rid))
            self.db.commit()

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            cur = self.db.execute(sql, args)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            r["receipt"] = Receipt.from_dict(json.loads(r["data"])) if r["data"] else None
        return rows

    def get(self, rid: int) -> dict:
        rows = self._rows("SELECT * FROM receipts WHERE id = ?", (rid,))
        if not rows:
            raise KeyError(rid)
        return rows[0]

    def states_by_fill(self, fill_ids: list[int]) -> dict[int, str]:
        """Состояние чека по каждому наливу; если чеков несколько — у последнего по id. Неизвестные налив-id не входят."""
        out: dict[int, str] = {}
        for i in range(0, len(fill_ids), 500):          # порциями: лимит параметров SQLite
            chunk = fill_ids[i:i + 500]
            with self.lock:
                rows = self.db.execute(
                    f"SELECT fill_id, state FROM receipts WHERE fill_id IN ({','.join('?' * len(chunk))}) ORDER BY id",
                    chunk).fetchall()
            out.update(rows)                            # поздний id перезаписывает ранний
        return out

    def unfinished(self) -> list[dict]:
        return self._rows(f"SELECT * FROM receipts WHERE state IN ({','.join('?' * len(UNFINISHED))}) ORDER BY id",
                          UNFINISHED)

    def waiting(self, pump: int) -> dict | None:
        rows = self._rows("SELECT * FROM receipts WHERE state = ? AND pump = ? ORDER BY id DESC LIMIT 1",
                          (CHOICE, pump))
        return rows[0] if rows else None

    def since(self, iso: str) -> list[dict]:
        return self._rows("SELECT * FROM receipts WHERE created >= ? ORDER BY id", (iso,))

    def recover_after_restart(self) -> list[int]:
        """Чеки, оставшиеся «в печати» от прошлого запуска, — в «не напечатан»: оператор сверит с лентой кассы."""
        ids = [r["id"] for r in self._rows("SELECT id, data FROM receipts WHERE state = ?", (PENDING,))]
        for rid in ids:
            self.set_state(rid, ERROR, error=KassaError("offline", RESTART_TEXT))
        return ids
