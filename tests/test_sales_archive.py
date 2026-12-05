import unittest
from datetime import datetime
from decimal import Decimal

from azsfront.bases import load_bases, tech_basis
from azsfront.controller import Journal
from azsfront.reports.doc import Table, is_wide
from azsfront.reports.html_out import to_html
from azsfront.sales.archive import (SORTS, TITLE, Filters, archive_doc, choices, filter_text, load, sale_row, select,
                                    totals)
from azsfront.tanks import load_tanks


def fill(**kw) -> dict:
    row = {"id": 1, "finished": "2026-10-30T19:24:22", "payment": "Ведомости", "pump": 4, "nozzle": 2,
           "fuel": "Аи-92-К5", "preset_kind": "", "preset_value": "", "price": "68.90", "volume": "20.00",
           "amount": "1378.00", "discount": "", "overfill": 0, "underfilled": ""}
    row.update(kw)
    return row


class SaleRowTests(unittest.TestCase):
    def test_volume_order(self):
        r = sale_row(fill(preset_kind="литры", preset_value="20"), None)
        self.assertEqual(r.order_price, Decimal("68.90"))
        self.assertEqual(r.order_volume, Decimal("20"))
        self.assertEqual(r.order_amount, Decimal("1378.00"))

    def test_money_order(self):
        r = sale_row(fill(preset_kind="рубли", preset_value="1000", price="79.90"), None)
        self.assertEqual(r.order_amount, Decimal("1000"))
        self.assertEqual(r.order_volume, Decimal("12.52"))

    def test_full_tank_order(self):
        r = sale_row(fill(preset_kind="полный бак", preset_value="0"), None)
        self.assertEqual(r.order_volume, Decimal("0"))
        self.assertEqual(r.order_amount, Decimal("0"))

    def test_no_order(self):
        r = sale_row(fill(), None)
        self.assertIsNone(r.order_volume)
        self.assertIsNone(r.order_amount)

    def test_money_order_zero_price(self):
        r = sale_row(fill(preset_kind="рубли", preset_value="500", price="0"), None)
        self.assertIsNone(r.order_volume)
        self.assertEqual(r.order_amount, Decimal("500"))

    def test_garbage_numbers(self):
        r = sale_row(fill(volume="abc", amount="", discount=None), None)
        self.assertIsNone(r.volume)
        self.assertIsNone(r.amount)
        self.assertEqual(r.discount, Decimal(0))

    def test_flags_and_fact(self):
        r = sale_row(fill(id=7, overfill=1, underfilled="1", volume="39.33", amount="3653.76"), 3)
        self.assertTrue(r.overfill and r.underfill)
        self.assertEqual((r.fill_id, r.volume, r.amount, r.tank), (7, Decimal("39.33"), Decimal("3653.76"), 3))
        self.assertEqual((r.basis, r.pump, r.nozzle, r.fuel), ("Ведомости", 4, 2, "Аи-92-К5"))


def rows6():
    """Шесть строк: VISA — безналичное, пост 6 — перелив, id 5 — недолив, «старое» — основание не из config."""
    spec = [(1, "2026-10-30T19:14:30", "VISA", 4, "Аи-92", 0, ""),
            (2, "2026-10-30T19:17:56", "Наличный расчет", 2, "Аи-92", 0, ""),
            (3, "2026-10-30T19:18:16", "Наличный расчет", 6, "ДТ", 1, ""),
            (4, "2026-10-30T19:24:22", "Ведомости", 4, "Аи-92", 0, ""),
            (5, "2026-10-30T19:10:00", "Ведомости", 2, "ДТ", 0, "1"),
            (6, "2026-10-30T19:30:00", "старое", 4, "ДТ", 0, "")]
    return [sale_row(fill(id=i, finished=t, payment=b, pump=p, fuel=fu, overfill=o, underfilled=u,
                          preset_kind="литры", preset_value="10", volume="10.00", amount="689.00",
                          discount="1.50"), None)
            for i, t, b, p, fu, o, u in spec]


def ids(rows):
    return [r.fill_id for r in rows]


class BadRecordTests(unittest.TestCase):
    def test_bad_record_row_stays(self):
        r = sale_row(fill(preset_kind="литры", preset_value="1e30", price="50"), None)
        self.assertIsNone(r.order_amount)
        r = sale_row(fill(preset_kind="рубли", preset_value="500", price="1e-30"), None)
        self.assertIsNone(r.order_volume)
        self.assertEqual(sale_row(fill(pump="abc", nozzle=None), None).pump, 0)

    def test_load_keeps_other_rows(self):
        j = Journal(":memory:")
        self.addCleanup(j.close)
        for pump, value in (("abc", "10"), (1, "1e30"), (1, "10")):
            j.db.execute("INSERT INTO fills (finished, pump, nozzle, fuel, preset_kind, preset_value, price, volume, "
                         "amount, payment) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         ("2026-10-30T10:00:00", pump, 1, "АИ-92", "литры", value, "50", "10", "500", "VISA"))
        j.db.commit()
        self.assertEqual(len(load(j, datetime(2026, 10, 30), datetime(2026, 10, 31), {}, [])), 3)


class SelectTests(unittest.TestCase):
    def setUp(self):
        self.rows = rows6()
        self.cl = {"VISA"}

    def test_default_passes_all(self):
        self.assertEqual(len(select(self.rows, Filters(), self.cl)), 6)

    def test_bases_fuels_pumps(self):
        self.assertEqual(ids(select(self.rows, Filters(bases=frozenset({"Ведомости"})), self.cl)), [5, 4])
        self.assertEqual(ids(select(self.rows, Filters(fuels=frozenset({"ДТ"})), self.cl)), [5, 3, 6])
        self.assertEqual(ids(select(self.rows, Filters(pumps=frozenset({2, 6})), self.cl)), [5, 2, 3])
        f = Filters(bases=frozenset({"Ведомости", "VISA"}), fuels=frozenset({"Аи-92"}), pumps=frozenset({4}))
        self.assertEqual(ids(select(self.rows, f, self.cl)), [1, 4])

    def test_payment_kinds(self):
        self.assertEqual(ids(select(self.rows, Filters(cash=False), self.cl)), [1])
        self.assertNotIn(1, ids(select(self.rows, Filters(cashless=False), self.cl)))
        none = select(self.rows, Filters(cash=False, cashless=False), self.cl)
        self.assertEqual(none, [])
        self.assertEqual(totals(none).count, 0)
        self.assertEqual(totals(none).amount, Decimal(0))

    def test_unknown_basis_is_cash(self):
        self.assertIn(6, ids(select(self.rows, Filters(cashless=False), self.cl)))

    def test_overfill_underfill(self):
        self.assertEqual(ids(select(self.rows, Filters(overfill=True), self.cl)), [3])
        self.assertEqual(ids(select(self.rows, Filters(underfill=True), self.cl)), [5])
        self.assertEqual(ids(select(self.rows, Filters(overfill=True, underfill=True), self.cl)), [5, 3])

    def test_sorts(self):
        self.assertEqual(ids(select(self.rows, Filters(), self.cl)), [5, 1, 2, 3, 4, 6])
        self.assertEqual(ids(select(self.rows, Filters(sort="pump"), self.cl)), [5, 2, 1, 4, 6, 3])
        self.assertEqual(ids(select(self.rows, Filters(sort="fuel"), self.cl)), [1, 2, 4, 5, 3, 6])
        self.assertEqual(ids(select(self.rows, Filters(sort="basis"), self.cl)), [1, 5, 4, 2, 3, 6])
        self.assertEqual(set(SORTS), {"time", "pump", "fuel", "basis"})

    def test_totals(self):
        rows = self.rows + [sale_row(fill(id=9, volume="", amount="x"), None)]
        t = totals(rows)
        self.assertEqual(t.count, 7)
        self.assertEqual(t.volume, Decimal("60.00"))
        self.assertEqual(t.amount, Decimal("4134.00"))
        self.assertEqual(t.order_volume, Decimal("60"))
        self.assertEqual(t.order_amount, Decimal("4134.00"))
        self.assertEqual(t.discount, Decimal("9.00"))

    def test_choices_merge(self):
        config = {"payments": {"Наличный расчет": {"kind": "cash"}, "VISA": {"kind": "cashless"}},
                  "pumps": [{"number": 2, "nozzles": [{"number": 1, "fuel": "Аи-95"}]}],
                  "lines": [{"name": "л", "nozzles": [{"pump": 4, "number": 1, "fuel": "Аи-92"}]}]}
        rows = [sale_row(fill(pump=9, payment="старое", fuel="ДТ"), None),
                sale_row(fill(pump=2, payment="VISA", fuel="Аи-95"), None)]
        bases, fuels, pumps = choices(rows, config, load_bases(config))
        self.assertEqual(bases, ["VISA", "Наличный расчет", "старое", tech_basis(load_bases(config)).name])
        self.assertEqual(fuels, ["Аи-92", "Аи-95", "ДТ"])
        self.assertEqual(pumps, [2, 4, 9])

    def test_load_reads_period_and_tank(self):
        j = Journal(":memory:")
        self.addCleanup(j.close)
        for t, p in (("2026-10-30T10:00:00", 1), ("2026-10-29T10:00:00", 1)):
            j.db.execute("INSERT INTO fills (finished, pump, nozzle, fuel, price, volume, amount, payment) "
                         "VALUES (?,?,?,?,?,?,?,?)", (t, p, 1, "АИ-92", "61.50", "10.00", "615.00", "VISA"))
        j.db.commit()
        config = {"tanks": [{"number": 3, "fuel": "АИ-92", "capacity": 10000, "volume": 5000}],
                  "lines": [{"name": "л", "nozzles": [{"pump": 1, "number": 1, "fuel": "АИ-92", "tank": 3}]}]}
        rows = load(j, datetime(2026, 10, 30), datetime(2026, 10, 30, 23, 59), config, load_tanks(config))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].tank, 3)
        self.assertEqual(rows[0].volume, Decimal("10.00"))


class DocTests(unittest.TestCase):
    def setUp(self):
        self.s, self.e = datetime(2026, 10, 30, 8, 10), datetime(2026, 10, 30, 21, 31)
        self.now = datetime(2026, 10, 30, 21, 32)

    def test_filter_text(self):
        f = Filters(fuels=frozenset({"ДТ", "Аи-92"}), pumps=frozenset({4}), overfill=True)
        self.assertEqual(filter_text(f), "основание: все; топливо: Аи-92, ДТ; ТРК: 4; платежи: наличный, безналичный; "
                                         "переливы; сортировка: по времени")
        self.assertEqual(filter_text(Filters(cash=False, cashless=False, underfill=True, sort="pump")),
                         "основание: все; топливо: все; ТРК: все; платежи: нет; недоливы; сортировка: по трк")

    def test_doc_table_and_total(self):
        rows = rows6() + [sale_row(fill(id=9, volume="", amount="x"), None)]
        tot = totals(rows)
        doc = archive_doc(rows, tot, Filters(), "АЗС 1", self.s, self.e, "Иванов", self.now)
        self.assertEqual(doc.title, TITLE)
        table = next(s for s in doc.sections if isinstance(s, Table))
        self.assertEqual(len(table.cols), 12)
        self.assertEqual(len(table.rows), 7)
        v = table.total.values
        self.assertEqual(v[1], "Итого (7)")
        self.assertIn("Итого (7)", to_html(doc))
        self.assertEqual((v[6], v[7], v[9], v[10], v[11]),
                         (tot.order_volume, tot.order_amount, tot.volume, tot.amount, tot.discount))
        self.assertTrue(is_wide(doc))
        html = to_html(doc)
        self.assertIn("Отбор: основание: все", html)
        self.assertIn("Период: 30.10.2026 08:10 — 30.10.2026 21:31", html)

    def test_file_stem(self):
        doc = archive_doc([], totals([]), Filters(), "АЗС", self.s, self.e, "", self.now)
        self.assertEqual(doc.file_stem, "Архив продаж ГСМ 30_10_2026 08_10 — 30_10_2026 21_31 от 30_10_2026 21_32_00")


if __name__ == "__main__":
    unittest.main()
