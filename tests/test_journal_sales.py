import os
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from azsfront.controller import Journal, Order
from azsfront.kassa.journal import ERROR, ReceiptJournal
from azsfront.kassa.service import KassaService
from azsfront.kassa.emul import EmulKassa
from azsfront.kassa.fuel import FuelReceipts
from azsfront.protocols.common import FillResult, PresetKind

D = Decimal
CARD = "банковская карта"

CONFIG = {
    "legal_entities": [{"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}],
    "fuels": [{"name": "АИ-92", "legal_entity": 1, "tax_group": 1, "subject": "подакцизный товар", "section": 1}],
    "payments": {
        "наличные": {"kind": "cash", "default": True, "receipt": True},
        CARD: {"kind": "cashless", "receipt": True},
    },
    "workstation": {"cashier": "Иванов И. И.", "cashier_inn": "740000000000"},
    "kassa": {"driver": "emul", "legal_entity": 1},
}

_journals: list[Journal] = []


def tearDownModule():
    for j in _journals:
        j.close()


def new_journal(path=":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


NZ = SimpleNamespace(pump=1, number=1, addr=1, fuel="АИ-92", line=SimpleNamespace(name="L1"))


def order(kind=PresetKind.VOLUME, value="10", **kw) -> Order:
    return Order(kind, D(value), D("61.50"), **kw)


class JournalSalesTest(unittest.TestCase):
    def setUp(self):
        self.j = new_journal()

    def add(self, o, volume, amount, pump=1, under=True):
        nz = SimpleNamespace(pump=pump, number=1, addr=1, fuel="АИ-92", line=SimpleNamespace(name="L1"))
        return self.j.add(nz, o, FillResult(D(volume), D(amount), D("61.50")), underfilled=under)

    def test_old_journal_gets_columns(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            db = sqlite3.connect(path)
            db.execute("""CREATE TABLE fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, finished TEXT, pump INTEGER, nozzle INTEGER,
                addr INTEGER, line TEXT, fuel TEXT, preset_kind TEXT, preset_value TEXT, price TEXT, volume TEXT,
                amount TEXT, prepaid TEXT, refund TEXT, payment TEXT, overfill INTEGER, transaction_no TEXT)""")
            db.commit()
            db.close()
            j = Journal(path)
            try:
                cols = {r[1] for r in j.db.execute("PRAGMA table_info(fills)")}
            finally:
                j.close()
            self.assertIn("paid", cols)
            self.assertIn("refund_done", cols)
            self.assertIn("underfilled", cols)
        finally:
            os.remove(path)

    def test_postpay_row_unpaid(self):
        row = self.add(order(postpay=True), "10", "615")
        self.assertEqual(row["paid"], "0")
        self.assertEqual(row["refund"], "")
        self.assertEqual(self.j.unpaid(1)["id"], row["id"])

    def test_postpay_zero_amount_not_unpaid(self):
        row = self.add(order(postpay=True), "0", "0")
        self.assertEqual(row["paid"], "")
        self.assertIsNone(self.j.unpaid(1))

    def test_settle_once(self):
        row = self.add(order(postpay=True), "10", "615")
        got = self.j.settle(row["id"], CARD, None)
        self.assertEqual(got["paid"], "1")
        self.assertEqual(got["payment"], CARD)
        self.assertIsNone(self.j.settle(row["id"], CARD, None))
        self.assertIsNone(self.j.unpaid(1))

    def test_volume_cashless_refund(self):
        row = self.add(order(payment=CARD), "6", "369.00")
        self.assertEqual(row["refund"], "246.00")

    def test_mark_refund_once(self):
        a = self.add(order(payment=CARD), "6", "369.00")
        self.assertTrue(self.j.mark_refund(a["id"], "Иванов"))
        self.assertFalse(self.j.mark_refund(a["id"], "Петров"))
        done = next(r for r in self.j.recent() if r["id"] == a["id"])["refund_done"]
        self.assertRegex(done, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\|Иванов$")


class RefundsByStationDecisionTest(unittest.TestCase):
    """Недолив в журнале — только строки, которые станция сочла недоливом; выборка «ждёт оплаты» идёт по индексу."""

    def setUp(self):
        self.j = new_journal()

    def add(self, **kw):
        nz = SimpleNamespace(pump=kw.pop("pump", 1), number=1, addr=1, fuel="АИ-92", line=SimpleNamespace(name="L1"))
        return self.j.add(nz, order(payment=CARD, kind=PresetKind.MONEY, value="100", prepaid=D("100")),
                          FillResult(D("1.62"), D("99.63"), D("61.50")), **kw)

    def test_penny_remainder_is_not_pending(self):
        row = self.add()                                    # станция: недолива нет
        self.assertEqual(row["underfilled"], "")

    def test_flagged_row(self):
        a = self.add(underfilled=True)
        self.assertEqual(a["underfilled"], "1")

    def plan(self, sql: str, args: tuple) -> str:
        return " ".join(r[3] for r in self.j.db.execute("EXPLAIN QUERY PLAN " + sql, args))

    def test_old_refund_index_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "j.db")
            Journal(path).close()
            db = sqlite3.connect(path)
            db.execute("CREATE INDEX fills_refund_open ON fills(id) WHERE underfilled = '1'")    # журнал прошлой версии
            db.commit()
            db.close()
            j = Journal(path)
            names = {r[0] for r in j.db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            j.close()
        self.assertNotIn("fills_refund_open", names)
        self.assertIn("fills_unpaid", names)

    def test_unpaid_uses_partial_index(self):
        captured = []
        orig = self.j._rows
        self.j._rows = lambda sql, args=(): (captured.append((sql, args)), orig(sql, args))[1]
        self.j.unpaid(1)
        self.assertEqual(len(captured), 1)
        self.assertIn("fills_unpaid", self.plan(*captured[0]))


class ReceiptsSkipUnpaidTest(unittest.TestCase):
    def setUp(self):
        self.j = new_journal()
        self.rj = ReceiptJournal(self.j)
        self.svc = KassaService(EmulKassa())
        self.svc.start()
        self.fr = FuelReceipts(CONFIG, self.rj, self.svc)

    def tearDown(self):
        self.svc.stop()

    def fill(self, o: Order):
        return self.j.add(NZ, o, FillResult(D("10"), D("615"), D("61.50")))

    def test_receipts_skip_unpaid(self):
        row = self.fill(order(postpay=True))
        self.assertIsNone(self.fr.on_fill(row))
        self.assertEqual(self.rj.unfinished(), [])
        self.assertIsNone(self.rj.waiting(1))
        # другой налив с чеком, чтобы restore_missing работал (считает наливы после первой записи о чеке)
        first = self.fill(order(payment="наличные"))
        self.assertIsNotNone(self.fr.on_fill(first))
        self.assertTrue(self.svc.wait_idle())
        unpaid = self.fill(order(postpay=True, payment="наличные"))
        paid_missing = self.fill(order(postpay=True, payment="наличные"))
        self.j.settle(paid_missing["id"], "наличные", None)     # оплачена, а записи о чеке нет
        restored = self.fr.restore_missing()
        self.assertEqual(len(restored), 1)
        rec = self.rj.get(restored[0])
        self.assertEqual(rec["fill_id"], paid_missing["id"])
        self.assertEqual(rec["state"], ERROR)
        with self.j.lock:
            n = self.j.db.execute("SELECT COUNT(*) FROM receipts WHERE fill_id = ?", (unpaid["id"],)).fetchone()[0]
        self.assertEqual(n, 0)

    def test_settled_fill_gets_receipt(self):
        row = self.fill(order(postpay=True))
        self.assertIsNone(self.fr.on_fill(row))
        got = self.j.settle(row["id"], "наличные", None)
        rid = self.fr.on_fill(got)
        self.assertIsNotNone(rid)
        self.assertTrue(self.svc.wait_idle())


if __name__ == "__main__":
    unittest.main()
