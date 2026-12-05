import unittest
from datetime import datetime
from decimal import Decimal

from azsfront.controller import Journal
from azsfront.shift.model import Shift
from azsfront.reports.html_out import to_html
from azsfront.reports.tech_act import default_period, tech_act, tech_act_doc

TECH = "технологический отпуск"


def put(j, finished, payment, fuel="АИ-95", volume="10.00"):
    j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment) "
                 "VALUES (?,?,?,?,?,?,?,?)", (finished, finished, 1, 2, fuel, volume, "500.00", payment))
    j.db.commit()


class TechActTests(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        put(self.j, "2026-10-15T10:05:00", TECH, volume="5.00")
        put(self.j, "2026-10-15T10:20:00", "наличный", volume="30.00")
        put(self.j, "2026-10-15T10:40:00", TECH, volume="7.50")
        put(self.j, "2026-10-14T10:10:00", TECH, volume="3.00")
        self.s, self.e = datetime(2026, 10, 15, 10, 0), datetime(2026, 10, 15, 11, 0)

    def test_only_tech_fills_in_period(self):
        act = tech_act(self.j, TECH, self.s, self.e)
        self.assertEqual(len(act.rows), 2)
        self.assertEqual(act.totals, {"АИ-95": Decimal("12.50")})

    def test_time_filter_cuts_technicians_only(self):
        act = tech_act(self.j, TECH, datetime(2026, 10, 15, 10, 30), self.e)
        self.assertEqual(len(act.rows), 1)

    def test_default_period_today(self):
        self.assertEqual(default_period(datetime(2026, 10, 15, 14, 0)),
                         (datetime(2026, 10, 15, 0, 0), datetime(2026, 10, 15, 14, 0)))

    def test_tech_act_period_from_shift(self):
        now = datetime(2026, 10, 21, 15, 0)
        op = Shift(1, 2, "open", "2026-10-21T08:00:00", "", "")
        cl = Shift(2, 1, "closed", "2026-10-20T08:00:00", "", "", closed_at="2026-10-20T20:00:00")
        self.assertEqual(default_period(now, op, cl), (datetime(2026, 10, 21, 8, 0), now))
        self.assertEqual(default_period(now, None, cl), (datetime(2026, 10, 20, 8, 0), datetime(2026, 10, 20, 20, 0)))
        self.assertEqual(default_period(now), (datetime(2026, 10, 21, 0, 0), now))

    def test_html_has_signatures_and_no_rubles(self):
        doc = tech_act_doc(tech_act(self.j, TECH, self.s, self.e), "АЗС <1>", "Иванов", "Петров", "ООО Тест",
                           now=datetime(2026, 10, 15, 12, 0, 5))
        html = to_html(doc)
        self.assertEqual(doc.file_stem, "akt_teh_20261015_120005")
        self.assertIn("Период: 15.10.2026 10:00 — 15.10.2026 11:00", html)
        for s in ("Акт технологического отпуска", "Представитель ООО Тест", "Итого", "12,50", "&lt;1&gt;"):
            self.assertIn(s, html)
        self.assertNotIn("₽", html)

    def test_between_ascending_and_payment_filter(self):
        rows = self.j.between(self.s, self.e)
        self.assertEqual([r["finished"] for r in rows],
                         ["2026-10-15T10:05:00", "2026-10-15T10:20:00", "2026-10-15T10:40:00"])
        self.assertEqual(len(self.j.between(self.s, self.e, "наличный")), 1)


if __name__ == "__main__":
    unittest.main()
