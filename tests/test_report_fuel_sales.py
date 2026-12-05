import unittest
from datetime import datetime
from decimal import Decimal as D

from azsfront.controller import Journal
from azsfront.kassa.journal import NO_RECEIPT, PRINTED, ReceiptJournal
from azsfront.reports.doc import Table
from azsfront.reports.fuel_sales import TITLE, fuel_sales_doc
from azsfront.reports.html_out import to_html
from azsfront.reports.period import Ctx, make_period
from azsfront.shift.journal import ShiftJournal

NOW = datetime(2026, 10, 23, 12, 0, 0)
TECH = "технологический отпуск"


def put(j, finished, payment, volume, amount, fuel="АИ-95", price="50.00", pump=1, nozzle=1):
    with j.lock:
        cur = j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment, price)"
                           " VALUES (?,?,?,?,?,?,?,?,?)",
                           (finished, finished, pump, nozzle, fuel, volume, amount, payment, price))
        j.db.commit()
        return cur.lastrowid


def tables(d):
    return [s for s in d.sections if isinstance(s, Table)]


class FuelSalesTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)
        s = self.sj.open("И", "1", "2026-10-20T08:00:00")
        self.sj.close(s.id, "И", "1", "2026-10-20T20:00:00", True, 1)
        self.sj.open("И", "1", "2026-10-21T08:00:00")                    # вторая смена открыта
        a = put(self.j, "2026-10-20T09:00:00", "Наличные", "6.00", "300.00")
        b = put(self.j, "2026-10-20T10:00:00", "Карта", "4.00", "200.00")
        put(self.j, "2026-10-20T11:00:00", TECH, "2.50", "0.00", fuel="ДТ")
        put(self.j, "2026-10-21T01:00:00", "Наличные", "7.00", "350.00")  # вне смен
        put(self.j, "2026-10-21T09:00:00", "Наличные", "5.00", "250.00")
        put(self.j, "2026-10-21T10:00:00", "Карта", "5.00", "400.00", price="80.00")
        rj = ReceiptJournal(self.j)
        rj.add(a, 1, "Наличные", D("300"), PRINTED)
        rj.add(b, 1, "Карта", D("200"), NO_RECEIPT)
        self.ctx = Ctx(self.j, self.sj, {}, NOW, "АЗС Тест", "Иванов")

    def doc(self, a=1, b=2):
        return fuel_sales_doc(self.ctx, make_period(self.sj, a, b, NOW))

    def test_rows_totals_receipts(self):
        d = self.doc()
        self.assertEqual(d.title, TITLE)
        rows = tables(d)[0].rows
        self.assertEqual(len(rows), 5)                        # налив вне смены не входит
        self.assertEqual([r.values[-1] for r in rows][:2], ["напечатан", "без чека"])
        self.assertEqual(rows[2].values[-1], "—")
        self.assertEqual([r.values[1] for r in rows], [1, 1, 1, 2, 2])
        by_fuel = tables(d)[2]
        self.assertEqual(by_fuel.total.values, ["Всего", D("22.50"), D("1150.00"), D("0")])
        self.assertEqual(tables(d)[1].rows[-1].values[:2], ["ДТ", TECH])
        h = to_html(d)
        for s in ("Наливы вне смен: 1, 7,00 л", "Смены № 1–2", "технологический отпуск"):
            self.assertIn(s, h)
        self.assertIn("Детальный отчёт по продажам ГСМ №1–2", d.file_stem)

    def test_null_volume_counts_zero(self):
        put(self.j, "2026-10-21T11:00:00", "Наличные", None, None, price=None)
        d = self.doc()
        self.assertEqual(len(tables(d)[0].rows), 6)
        self.assertEqual(tables(d)[2].total.values, ["Всего", D("22.50"), D("1150.00"), D("0")])
        to_html(d)

    def test_open_last_shift_until_now(self):
        put(self.j, "2026-10-23T11:00:00", "Наличные", "1.00", "50.00")   # до NOW
        put(self.j, "2026-10-23T13:00:00", "Наличные", "9.00", "450.00")  # после NOW
        self.assertEqual(len(tables(self.doc())[0].rows), 6)


if __name__ == "__main__":
    unittest.main()
