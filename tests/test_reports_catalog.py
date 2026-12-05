import unittest
from datetime import datetime
from decimal import Decimal as D

from azsfront.controller import Journal
from azsfront.reports.catalog import BY_KEY, NO_TECH_BASIS, REPORTS
from azsfront.reports.doc import Text
from azsfront.reports.html_out import to_html
from azsfront.reports.period import Ctx, make_period
from azsfront.shift.journal import ShiftJournal
from azsfront.shift.model import CounterReading

NOW = datetime(2026, 10, 23, 12, 0, 0)
TECH = "технологический отпуск"
CFG = {"payments": {"Наличные": {"kind": "cash", "default": True}, "Карта": {"kind": "cashless"},
                    TECH: {"kind": "cash", "tech": True}}}


def put(j, finished, payment, volume, amount):
    with j.lock:
        j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment)"
                     " VALUES (?,?,?,?,?,?,?,?)", (finished, finished, 1, 1, "АИ-95", volume, amount, payment))
        j.db.commit()


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)
        s = self.sj.open("Иванов", "1", "2026-10-21T08:00:00")
        self.sj.set_counters(s.id, "start", [CounterReading(1, 1, "АИ-95", D("100"))])
        put(self.j, "2026-10-21T09:00:00", "Наличные", "6.00", "300.00")
        put(self.j, "2026-10-21T10:00:00", TECH, "2.00", "0.00")
        self.sj.set_counters(s.id, "end", [CounterReading(1, 1, "АИ-95", D("108"))])
        self.sj.close(s.id, "Иванов", "1", "2026-10-21T20:00:00", True, 1)
        self.period = make_period(self.sj, 1, 1, NOW)

    def ctx(self, cfg=CFG):
        return Ctx(self.j, self.sj, cfg, NOW, "АЗС Тест", "Иванов")

    def test_keys_and_order(self):
        self.assertEqual([k.key for k in REPORTS], ["shift", "fuel_sales", "fuel_movement", "revenue", "tech_act", "discounts"])
        self.assertEqual([k.single for k in REPORTS], [True, False, False, False, False, False])
        self.assertEqual(REPORTS[0].title, "Сменный отчёт")
        self.assertEqual(REPORTS[-2].title, "Акт технологического отпуска")
        self.assertEqual(set(BY_KEY), {k.key for k in REPORTS})

    def test_every_kind_builds(self):
        for kind in REPORTS:
            with self.subTest(kind.key):
                doc = kind.build(self.ctx(), self.period)
                self.assertTrue(doc.title)
                self.assertTrue(doc.file_stem)
                self.assertTrue(to_html(doc))

    def test_tech_act_content(self):
        html = to_html(BY_KEY["tech_act"].build(self.ctx(), self.period))
        self.assertIn("2,00", html)
        self.assertIn("Смена № 1", html)

    def test_tech_act_without_basis(self):
        import azsfront.reports.catalog as cat
        orig = cat.load_bases
        cat.load_bases = lambda config: []
        try:
            doc = BY_KEY["tech_act"].build(self.ctx(), self.period)
        finally:
            cat.load_bases = orig
        self.assertEqual([s.lines for s in doc.sections if isinstance(s, Text)], [[NO_TECH_BASIS]])


if __name__ == "__main__":
    unittest.main()
