import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from azsfront.controller import Journal
from azsfront.kassa.journal import CHOICE, ERROR, NO_RECEIPT, PENDING, PRINTED, RESTART_TEXT, ReceiptJournal
from azsfront.kassa.model import KassaError, Payment, Receipt, ReceiptKind, ReceiptLine, ReceiptResult

D = Decimal


def receipt() -> Receipt:
    return Receipt(ReceiptKind.SELL, "ОСН", "Иванов", "", [ReceiptLine("АИ-92", D("61.50"), D("10.000"),
                   D("615.00"), 1, "товар", 1)], [Payment("cash", D("1000"))], fact=True)


class ReceiptJournalTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.rj = ReceiptJournal(self.j)

    def tearDown(self):
        self.j.close()

    def test_add_and_get(self):
        rid = self.rj.add(7, 1, "наличные", D("615.00"), PENDING, receipt())
        row = self.rj.get(rid)
        self.assertEqual((row["fill_id"], row["pump"], row["state"], row["payment"]), (7, 1, PENDING, "наличные"))
        self.assertEqual(row["amount"], "615.00")
        self.assertEqual(row["receipt"], receipt())
        self.assertTrue(row["created"])

    def test_states(self):
        rid = self.rj.add(1, 2, "наличные", D("615.00"), PENDING, receipt())
        self.rj.set_state(rid, PRINTED, result=ReceiptResult(5, "0123456789", 3, 2, "2026-10-20T10:00:00", "т"))
        row = self.rj.get(rid)
        self.assertEqual((row["state"], row["fd"], row["fp"], row["shift"], row["number"]),
                         (PRINTED, 5, "0123456789", 3, 2))
        self.assertEqual(row["printed_at"], "2026-10-20T10:00:00")
        rid2 = self.rj.add(2, 2, "наличные", D("1"), PENDING, receipt())
        self.rj.set_state(rid2, ERROR, error=KassaError("no_paper"))
        row2 = self.rj.get(rid2)
        self.assertEqual((row2["error_code"], row2["error_text"]), ("no_paper", "Кончилась бумага в кассе"))
        self.rj.set_state(rid2, NO_RECEIPT, decided_by="operator")
        self.assertEqual(self.rj.get(rid2)["decided_by"], "operator")

    def test_error_without_receipt(self):
        rid = self.rj.add(3, 1, "наличные", D("615.00"), ERROR, error=KassaError("bad_receipt", "нет кассира"))
        row = self.rj.get(rid)
        self.assertIsNone(row["receipt"])
        self.assertEqual(row["error_text"], "нет кассира")

    def test_waiting_per_pump(self):
        self.assertIsNone(self.rj.waiting(1))
        a = self.rj.add(1, 1, "наличные", D("1"), CHOICE)
        self.rj.add(2, 2, "наличные", D("1"), CHOICE)
        self.assertEqual(self.rj.waiting(1)["id"], a)
        self.rj.set_state(a, NO_RECEIPT)
        self.assertIsNone(self.rj.waiting(1))

    def test_unfinished(self):
        ids = [self.rj.add(i, 1, "н", D("1"), s) for i, s in enumerate([CHOICE, PENDING, ERROR, PRINTED,
                                                                         NO_RECEIPT])]
        self.assertEqual([r["id"] for r in self.rj.unfinished()], ids[:3])

    def test_since(self):
        rid = self.rj.add(1, 1, "н", D("1"), PRINTED)
        self.assertEqual([r["id"] for r in self.rj.since("2000-01-01")], [rid])
        self.assertEqual(self.rj.since("2999-01-01"), [])

    def test_recover_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "j.sqlite3"
            j = Journal(path)
            rj = ReceiptJournal(j)
            rid = rj.add(1, 1, "наличные", D("615.00"), PENDING, receipt())
            done = rj.add(2, 1, "наличные", D("615.00"), PRINTED, receipt())
            j.close()
            j2 = Journal(path)
            rj2 = ReceiptJournal(j2)
            self.assertEqual(rj2.recover_after_restart(), [rid])
            row = rj2.get(rid)
            self.assertEqual((row["state"], row["error_code"]), (ERROR, "offline"))
            self.assertEqual(row["error_text"], "программа перезапущена во время печати — проверьте последний чек "
                                                "на кассе и повторите при необходимости")
            self.assertEqual(row["error_text"], RESTART_TEXT)
            self.assertEqual(rj2.get(done)["state"], PRINTED)
            j2.close()


if __name__ == "__main__":
    unittest.main()
