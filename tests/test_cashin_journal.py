"""Журнал купюр: состояния, итог сеанса, спорные купюры, счётчик кассеты."""

import unittest
from decimal import Decimal

from azsfront.cashin.journal import CashInJournal
from azsfront.cashin.model import BillType
from azsfront.controller import Journal

B500, B100 = BillType(4, Decimal(500), "RUS"), BillType(2, Decimal(100), "RUS")


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.j = CashInJournal(Journal(":memory:"))
        self.sid = self.j.open_session(Decimal(5000), "sale")

    def total(self):
        return self.j.session(self.sid)["total"]

    def test_credit_counts_once(self):
        b = self.j.stacking(self.sid, B500)
        self.assertEqual(self.total(), Decimal(0))
        self.assertEqual(self.j.pending()["id"], b)
        self.assertTrue(self.j.credit(b))
        self.assertFalse(self.j.credit(b))
        self.assertEqual((self.total(), self.j.pending()), (Decimal(500), None))

    def test_returned(self):
        b = self.j.stacking(self.sid, B500)
        self.j.returned(b)
        self.j.add_returned(self.sid, B100, "лишняя")
        self.assertEqual([r["state"] for r in self.j.bills()], ["returned", "returned"])
        self.assertEqual((self.total(), self.j.cassette_count()), (Decimal(0), 0))

    def test_dispute_and_resolve(self):
        a, b = self.j.stacking(self.sid, B500), self.j.stacking(self.sid, B100)
        self.j.dispute(a, "питание")
        self.j.dispute(b, "питание")
        self.assertEqual((len(self.j.disputed()), self.total(), self.j.cassette_count()), (2, Decimal(0), 2))
        self.assertTrue(self.j.resolve(a, True, "Иванов"))
        self.assertTrue(self.j.resolve(b, False, "Иванов"))
        self.assertFalse(self.j.resolve(a, False, "Петров"))        # решение принимается один раз
        self.assertEqual((self.j.disputed(), self.total()), ([], Decimal(500)))
        self.assertEqual(self.j.bills()[0]["decided_by"], "Иванов")

    def test_interrupt_and_cassette(self):
        self.j.credit(self.j.stacking(self.sid, B500))
        self.j.interrupt_open()
        self.assertEqual((self.j.session(self.sid)["state"], self.total()), ("interrupted", Decimal(500)))
        self.assertEqual(self.j.cassette_count(), 1)
        self.j.reset_cassette("Иванов")
        self.assertEqual(self.j.cassette_count(), 0)
        self.j.credit(self.j.stacking(self.sid, B100))
        self.assertEqual(self.j.cassette_count(), 1)

    def test_unknown_bill_is_disputed(self):
        self.j.add_disputed(None, None, "без команды")
        self.assertEqual(self.j.disputed()[0]["amount"], Decimal(0))


if __name__ == "__main__":
    unittest.main()
