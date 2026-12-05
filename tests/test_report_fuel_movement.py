import unittest
from datetime import datetime
from decimal import Decimal as D

from azsfront.controller import Journal
from azsfront.levels.journal import Measure, Receipt, TankJournal
from azsfront.reports.doc import Heading, Table, Text
from azsfront.reports.fuel_movement import TITLE, fuel_movement_doc
from azsfront.reports.html_out import to_html
from azsfront.reports.period import Ctx, make_period
from azsfront.shift.journal import ShiftJournal

NOW = datetime(2026, 10, 23, 12, 0, 0)
TECH = "технологический отпуск"


def put(j, finished, volume, payment="наличные", fuel="АИ-92", pump=1, nozzle=1):
    with j.lock:
        j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment)"
                     " VALUES (?,?,?,?,?,?,?,?)", (finished, finished, pump, nozzle, fuel, volume, "0", payment))
        j.db.commit()


def at(hm, day=20):
    return datetime.fromisoformat(f"2026-10-{day}T{hm}:00")


def tables(d):
    return [s for s in d.sections if isinstance(s, Table)]


def config(**tank):
    t = {"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": 6500, **tank}
    return {"tanks": [t], "lines": [{"name": "л", "nozzles": [
        {"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "61.50"}]}]}


class FuelMovementTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)
        self.tj = TankJournal(self.j)
        s = self.sj.open("И", "1", "2026-10-20T08:00:00")
        self.sj.close(s.id, "И", "1", "2026-10-20T20:00:00", True, 1)

    def doc(self, cfg):
        ctx = Ctx(self.j, self.sj, cfg, NOW, "АЗС Тест", "Иванов")
        return fuel_movement_doc(ctx, make_period(self.sj, 1, 1, NOW))

    def test_movement_with_receipt_and_inventory(self):
        cfg = config(since="2026-10-01T00:00:00")
        put(self.j, "2026-10-20T09:00:00", "10.00")
        put(self.j, "2026-10-20T11:00:00", "7.00", payment=TECH)             # техотпуск не в расходе
        before = Measure(tank=1, at=at("09:50"), user="Петров", volume_l=D("6490"), base=False)
        after = Measure(tank=1, at=at("10:30"), user="Петров", volume_l=D("7490"), base=False,
                        calc_l=D("7490"), diff_l=D("0"))
        self.tj.add_receipt_with_measures(
            Receipt(tank=1, started_at=at("10:00"), at=at("10:30"), user="Петров", accepted_l=D("1000"),
                    doc_l=D("1005"), doc_density=D("745.5"), doc_temperature=D("12.5"), doc_mass_kg=D("749"),
                    sold_l=D("2")), before, after)
        put(self.j, "2026-10-20T15:00:00", "5.00")
        self.tj.add_measure(Measure(tank=1, at=at("19:00"), user="Сидоров", volume_l=D("7480"),
                                    calc_l=D("7485"), diff_l=D("-5")))
        d = self.doc(cfg)
        self.assertEqual(d.title, TITLE)
        row = tables(d)[0].rows[0]
        self.assertEqual(row.values[2:], [D("6500"), D("1000"), D("15"), D("7485"), D("7480"), D("-5")])
        self.assertTrue(row.alarm)
        rec = tables(d)[1].rows
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0].values[1:4], [1, "АИ-92", D("1005")])
        self.assertEqual(rec[0].values[-1], "Петров")
        meas = tables(d)[2].rows
        self.assertEqual([m.values[2] for m in meas], ["Петров", "Петров", "Сидоров"])
        self.assertEqual(meas[2].values[3:], [D("7480"), D("5") + D("7480"), D("-5")])
        h = to_html(d)
        self.assertIn("color:#c00", h)
        self.assertIn("Движение ГСМ №1", d.file_stem)

    def test_no_alarm_when_balanced(self):
        put(self.j, "2026-10-20T09:00:00", "10.00")
        self.tj.add_measure(Measure(tank=1, at=at("19:00"), user="И", volume_l=D("6490")))
        row = tables(self.doc(config(since="2026-10-01T00:00:00")))[0].rows[0]
        self.assertEqual(row.values[2:], [D("6500"), D("0"), D("10"), D("6490"), D("6490"), D("0")])
        self.assertFalse(row.alarm)

    def test_fill_exactly_at_start_counted_once(self):     # налив ровно в начало периода не вычитается дважды
        put(self.j, "2026-10-20T08:00:00", "10.00")
        row = tables(self.doc(config(since="2026-10-01T00:00:00")))[0].rows[0]
        self.assertEqual(row.values[2:], [D("6490"), D("0"), D("0"), D("6490"), D("6490"), D("0")])
        self.assertFalse(row.alarm)

    def test_unknown_start(self):          # резервуар заведён позже начала периода
        put(self.j, "2026-10-20T12:00:00", "10.00")
        row = tables(self.doc(config(since="2026-10-20T10:00:00")))[0].rows[0]
        self.assertIsNone(row.values[2])
        self.assertIsNone(row.values[5])
        self.assertIsNone(row.values[7])
        self.assertIsNotNone(row.values[6])
        self.assertEqual(row.values[6], D("6490"))
        self.assertFalse(row.alarm)

    def test_empty_sections_texts(self):
        d = self.doc(config(since="2026-10-01T00:00:00"))
        texts = [s.lines for s in d.sections if isinstance(s, Text)]
        self.assertEqual(texts, [["Поступлений не было"], ["Замеров не было"]])
        self.assertEqual(len(tables(d)), 1)
        self.assertEqual([s.text for s in d.sections if isinstance(s, Heading)],
                         ["Резервуары", "Поступления", "Замеры"])
        to_html(d)

    def test_tech_not_in_outgo(self):
        put(self.j, "2026-10-20T09:00:00", "10.00", payment=TECH)
        put(self.j, "2026-10-20T10:00:00", "4.00")
        row = tables(self.doc(config(since="2026-10-01T00:00:00")))[0].rows[0]
        self.assertEqual(row.values[4], D("4"))
        self.assertEqual(row.values[5], D("6496"))

    def test_read_error_text(self):
        bad = {"tanks": [{"number": "x"}]}
        d = self.doc(bad)
        self.assertEqual(len(d.sections), 1)
        self.assertIsInstance(d.sections[0], Text)
        self.assertTrue(d.sections[0].lines[0].startswith("Резервуары: "))
        to_html(d)


if __name__ == "__main__":
    unittest.main()
