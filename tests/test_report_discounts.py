import json
import unittest
from datetime import datetime
from decimal import Decimal as D

from azsfront.controller import Journal
from azsfront.reports.catalog import BY_KEY, REPORTS
from azsfront.reports.discounts import TITLE, discounts_doc
from azsfront.reports.doc import Table, Text, is_wide
from azsfront.reports.fuel_sales import fuel_sales_doc
from azsfront.reports.html_out import to_html
from azsfront.reports.period import Ctx, make_period
from azsfront.reports.revenue import revenue_doc
from azsfront.reports.shift_report import shift_doc, shift_report
from azsfront.shift.journal import ShiftJournal

NOW = datetime(2026, 10, 29, 12, 0, 0)
CARD = "банковская карта"
LIST = json.dumps([{"code": 1, "name": "Зелёные 80 к", "sum": "20.00"},
                   {"code": 2, "name": "От 20 л", "sum": "25.00"}], ensure_ascii=False)


def put(j, finished, payment, volume, amount, discounts="", discount="", base_price="", fuel="АИ-92", price="61.50"):
    with j.lock:
        j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment, price,"
                     " base_price, discount, discounts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (finished, finished, 1, 1, fuel, volume, amount, payment, price, base_price, discount, discounts))
        j.db.commit()


def tables(d):
    return [s for s in d.sections if isinstance(s, Table)]


class DiscountReportsTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)
        s = self.sj.open("И", "1", "2026-10-29T08:00:00")
        put(self.j, "2026-10-29T09:00:00", CARD, "25.00", "1492.50", LIST, "45.00", "61.50", price="59.70")
        put(self.j, "2026-10-29T10:00:00", CARD, "10.00", "615.00")           # без скидки (пустые значения)
        self.sj.close(s.id, "И", "1", "2026-10-29T20:00:00", True, 1)
        self.ctx = Ctx(self.j, self.sj, {}, NOW, "АЗС Тест", "Иванов")
        self.period = make_period(self.sj, 1, 1, NOW)

    def test_fuel_sales_columns(self):
        d = fuel_sales_doc(self.ctx, self.period)
        t = tables(d)
        self.assertEqual([c.title for c in t[0].cols][-6:],
                         ["Цена", "Цена без скидки", "Литры", "Сумма, ₽", "Скидка, ₽", "Чек"])
        self.assertEqual(len(t[0].cols), 12)
        self.assertTrue(is_wide(d))
        v = [r.values for r in t[0].rows]
        self.assertEqual((v[0][7], v[0][10]), (D("61.50"), D("45.00")))
        self.assertEqual((v[1][7], v[1][10]), (None, D(0)))
        self.assertEqual(t[1].cols[-1].title, "Скидка, ₽")
        self.assertEqual(t[1].rows[0].values[-1], D("45.00"))
        self.assertEqual(t[2].cols[-1].title, "Скидка, ₽")
        self.assertEqual(t[2].total.values[-1], D("45.00"))

    def test_shift_sales(self):
        s = self.sj.all()[0]
        r = shift_report(self.sj, self.j, {}, s, NOW)
        self.assertEqual(r.sales[("АИ-92", CARD)], (D("35.00"), D("2107.50"), D("45.00")))
        d = shift_doc(r, "АЗС Тест", now=NOW)
        sales = [t for t in tables(d) if t.cols[0].title == "Основание"][0]
        self.assertEqual([c.title for c in sales.cols],
                         ["Основание", "Литры", "Наличные, ₽", "Безналичные, ₽", "Скидка, ₽"])
        self.assertEqual(sales.rows[1].values[-1], D("45.00"))

    def test_revenue_by_basis(self):
        t = tables(revenue_doc(self.ctx, self.period))[1]
        self.assertEqual([c.title for c in t.cols], ["Основание", "Литры", "Сумма, ₽", "Скидка, ₽"])
        self.assertEqual(t.rows[0].values[-1], D("45.00"))
        self.assertEqual(t.total.values[-1], D("45.00"))

    def test_discounts_report(self):
        d = discounts_doc(self.ctx, self.period)
        self.assertEqual(d.title, TITLE)
        t = tables(d)[0]
        self.assertEqual([r.values for r in t.rows],
                         [[1, "Зелёные 80 к", CARD, "АИ-92", D("25.00"), D("20.00")],
                          [2, "От 20 л", CARD, "АИ-92", D("25.00"), D("25.00")]])
        self.assertEqual(t.total.values[-1], D("45.00"))
        to_html(d)

    def test_no_discounts(self):
        with self.j.lock:
            self.j.db.execute("UPDATE fills SET discounts='', discount=''")
            self.j.db.commit()
        d = discounts_doc(self.ctx, self.period)
        self.assertEqual([s for s in d.sections if isinstance(s, Text)][0].lines, ["Скидок за период не было"])
        self.assertFalse(tables(d))

    def test_zero_sums_skipped(self):
        zero = json.dumps([{"code": 4, "name": "Фикс", "sum": "0.00"}], ensure_ascii=False)
        put(self.j, "2026-10-29T10:30:00", CARD, "5.00", "307.50", zero, "0.00", "61.50")
        t = tables(discounts_doc(self.ctx, self.period))[0]
        self.assertEqual([r.values[0] for r in t.rows], [1, 2])
        self.assertEqual(t.total.values[-1], D("45.00"))
        with self.j.lock:
            self.j.db.execute("DELETE FROM fills WHERE discounts != ? OR discounts IS NULL", (zero,))
            self.j.db.commit()
        d = discounts_doc(self.ctx, self.period)
        self.assertEqual([s for s in d.sections if isinstance(s, Text)][0].lines, ["Скидок за период не было"])

    def test_broken_json_skipped(self):
        put(self.j, "2026-10-29T10:30:00", CARD, "5.00", "300.00", "{не json", "3.00", "61.50")
        t = tables(discounts_doc(self.ctx, self.period))[0]
        self.assertEqual(len(t.rows), 2)
        self.assertEqual(t.total.values[-1], D("45.00"))

    def test_catalog(self):
        self.assertEqual(len(REPORTS), 6)
        self.assertEqual(REPORTS[-1].key, "discounts")
        self.assertIs(BY_KEY["discounts"].build, discounts_doc)
        self.assertFalse(REPORTS[-1].single)


if __name__ == "__main__":
    unittest.main()
