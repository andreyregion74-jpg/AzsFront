import unittest
from datetime import datetime
from decimal import Decimal

from azsfront.controller import Journal
from azsfront.levels.journal import Measure, Receipt, TankJournal
from azsfront.levels.shift_tanks import COLUMNS, ROWS, Column, TankShift, shift_tanks
from azsfront.tanks import stock_at

D = Decimal
TECH = "технологический отпуск"
S = datetime(2026, 10, 15, 8, 0, 0)
E = datetime(2026, 10, 15, 20, 0, 0)
CAL = {"calibration": {"points": [[0, 0], [1000, 10000]]}}      # 1 мм = 10 л


def dt(hm: str, day: int = 15) -> datetime:
    h, m = hm.split(":")
    return datetime(2026, 10, day, int(h), int(m), 0)


def cfg(tanks):
    nozzles = [{"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "61.50"}]
    return {"tanks": tanks, "lines": [{"name": "л", "nozzles": nozzles}]}


def t92(**kw):
    return {"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": 6500, "since": "2026-10-15T07:00:00", **kw}


def put(j, finished, volume, payment="наличные"):
    j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment) "
                 "VALUES (?,?,?,?,?,?,?,?)", (finished, finished, 1, 1, "АИ-92", volume, "0", payment))
    j.db.commit()


def receipt(at, acc, density=None, temp=None):
    return Receipt(tank=1, started_at=at, at=at, user="И", accepted_l=D(acc),
                   density=None if density is None else D(density),
                   temperature=None if temp is None else D(temp))


def measure(at, vol, **kw):
    return Measure(tank=1, at=at, user="И", volume_l=D(vol), **kw)


class ShiftTanksTests(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.tj = TankJournal(self.j)

    def calc(self, config, start=S, end=E):
        return shift_tanks(config, self.j, self.tj, {TECH}, start, end)

    def full_day(self):
        """Налив 10 л, приём 1000 л без замера «после», техотпуск 3 л, замер 7480 л, налив 5 л после замера."""
        put(self.j, "2026-10-15T09:00:00", "10")
        self.tj.add_receipt(receipt(dt("10:00"), "1000", "745.0", "12"))
        put(self.j, "2026-10-15T11:00:00", "3", payment=TECH)
        self.tj.add_measure(measure(dt("14:00"), "7480", density=D("746.0"), temperature=D("14"),
                                    water_mm=5, water_l=D("12")))
        put(self.j, "2026-10-15T15:00:00", "5")

    def test_constants(self):
        self.assertEqual([k for k, _ in COLUMNS], ["start", "received", "sold", "calc", "fact", "diff", "water"])
        self.assertEqual(COLUMNS[0][1], "На начало смены")
        self.assertEqual([k for k, _ in ROWS], ["level_mm", "volume_l", "density", "mass_kg", "temperature"])
        self.assertEqual(Column(), Column(None, None, None, None, None))

    def test_columns(self):
        self.full_day()
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["start"].volume_l, D("6500"))
        self.assertEqual(t.cols["received"].volume_l, D("1000"))
        self.assertEqual(t.cols["received"].density, D("745.0"))
        self.assertEqual(t.cols["received"].temperature, D("12"))
        self.assertEqual(t.cols["received"].mass_kg, D("745.0"))
        self.assertEqual(t.cols["sold"].volume_l, D("15"))            # техотпуск не входит
        self.assertEqual(t.cols["calc"].volume_l, D("7485"))
        self.assertEqual(t.cols["fact"].volume_l, D("7475"))          # 7480 − 5 после замера
        self.assertEqual(t.cols["diff"].volume_l, D("-10"))
        self.assertEqual(t.cols["fact"].density, D("746.0"))
        self.assertEqual(t.cols["fact"].temperature, D("14"))
        self.assertEqual((t.cols["water"].level_mm, t.cols["water"].volume_l), (D("5"), D("12")))
        self.assertEqual(t.title, "№ 1 (АИ-92)")
        self.assertEqual(t.item, "1 (АИ-92)")
        self.assertEqual(list(t.cols), [k for k, _ in COLUMNS])

    def test_masses_and_diff_mass(self):
        self.full_day()
        t = self.calc(cfg([t92()]))[0]
        # на начало плотности нет; расчёт — последние известные ≤ end: замер 746.0
        self.assertEqual(t.cols["calc"].density, D("746.0"))
        self.assertEqual(t.cols["calc"].mass_kg, D("5583.8"))          # 7485 × 746 / 1000 = 5583.81
        self.assertEqual(t.cols["fact"].mass_kg, D("5576.4"))          # 7475 × 746 / 1000 = 5576.35
        self.assertEqual(t.cols["diff"].mass_kg, D("-7.4"))            # 5576.4 − 5583.8
        self.assertIsNone(t.cols["sold"].mass_kg)                      # плотности на начало нет

    def test_no_measure_fact_dash(self):
        put(self.j, "2026-10-15T09:00:00", "10")
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["fact"], Column())
        self.assertEqual(t.cols["diff"], Column())
        self.assertEqual(t.cols["water"], Column())
        self.assertEqual(t.cols["calc"].volume_l, D("6490"))

    def test_unknown_start(self):
        put(self.j, "2026-10-15T09:00:00", "10")
        t = self.calc(cfg([t92(since="2026-10-15T12:00:00")]))[0]     # заведён позже начала смены
        for key in ("start", "calc", "diff"):
            self.assertIsNone(t.cols[key].volume_l, key)
            self.assertIsNone(t.cols[key].mass_kg, key)
            self.assertIsNone(t.cols[key].level_mm, key)
        self.assertEqual(t.cols["received"].volume_l, D("0"))

    def test_unknown_start_with_measure(self):
        self.tj.add_measure(measure(dt("14:00"), "7000"))
        t = self.calc(cfg([t92(since="2026-10-15T12:00:00")]))[0]
        self.assertIsNone(t.cols["start"].volume_l)
        self.assertIsNone(t.cols["diff"].volume_l)
        self.assertEqual(t.cols["fact"].volume_l, D("7000"))

    def test_two_receipts_density_dash(self):
        self.tj.add_receipt(receipt(dt("10:00"), "1000", "745.0", "12"))
        self.tj.add_receipt(receipt(dt("12:00"), "500", "750.0", "13"))
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["received"].volume_l, D("1500"))
        self.assertIsNone(t.cols["received"].density)
        self.assertIsNone(t.cols["received"].temperature)
        self.assertEqual(t.cols["received"].mass_kg, D("1120.0"))     # 745 + 375

    def test_two_receipts_one_density_unknown(self):
        self.tj.add_receipt(receipt(dt("10:00"), "1000", "745.0"))
        self.tj.add_receipt(receipt(dt("12:00"), "500"))
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["received"].volume_l, D("1500"))
        self.assertIsNone(t.cols["received"].mass_kg)

    def test_level_by_calibration(self):
        self.tj.add_measure(measure(dt("07:30"), "6500", water_mm=10, water_l=D("20")))   # до начала смены
        self.tj.add_measure(measure(dt("14:00"), "7000", water_mm=10, water_l=D("30")))
        t = self.calc(cfg([t92(**CAL)]))[0]
        self.assertEqual(t.cols["start"].level_mm, D("652.0"))        # (6500 + вода 20 л) / 10
        self.assertEqual(t.cols["fact"].level_mm, D("703.0"))         # (7000 + вода 30 л) / 10
        self.assertEqual(t.cols["calc"].level_mm, D("653.0"))         # расчёт 6500 + вода 30 л последнего замера ≤ end
        self.assertIsNone(t.cols["received"].level_mm)
        self.assertIsNone(t.cols["sold"].level_mm)
        t = self.calc(cfg([t92()]))[0]                                # без градуировки
        for key, c in t.cols.items():
            if key != "water":                                        # в «Вода» уровень — мм воды из замера
                self.assertIsNone(c.level_mm, key)

    def test_water_l_from_calibration(self):
        self.tj.add_measure(measure(dt("14:00"), "7000", water_mm=10))
        t = self.calc(cfg([t92(**CAL)]))[0]
        self.assertEqual((t.cols["water"].level_mm, t.cols["water"].volume_l), (D("10"), D("100")))
        self.assertEqual(t.cols["fact"].level_mm, D("710.0"))         # (7000 + 100) / 10

    def test_mass_rounding(self):
        self.tj.add_measure(measure(dt("07:30"), "1000.5", density=D("745.5")))   # 745.87275 → 745.9
        t = self.calc(cfg([t92(volume=None)]))[0]
        self.assertEqual(t.cols["start"].volume_l, D("1000.5"))
        self.assertEqual(t.cols["start"].mass_kg, D("745.9"))
        self.tj.add_measure(measure(dt("07:31"), "0.5", density=D("100.0")))      # 0.05 → HALF_UP 0.1
        t = self.calc(cfg([t92(volume=None)]))[0]
        self.assertEqual(t.cols["start"].mass_kg, D("0.1"))

    def test_sold_mass_by_start_density(self):
        self.tj.add_measure(measure(dt("07:30"), "6500", density=D("740.0")))
        put(self.j, "2026-10-15T09:00:00", "10")
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["sold"].mass_kg, D("7.4"))
        self.assertEqual(t.cols["start"].density, D("740.0"))

    def test_fill_at_start_once(self):
        put(self.j, "2026-10-15T08:00:00", "10")                      # ровно в S
        put(self.j, "2026-10-15T08:00:01", "4")
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["start"].volume_l, D("6490"))         # налив в S уменьшает начало
        self.assertEqual(t.cols["sold"].volume_l, D("4"))             # и не входит в расход
        self.assertEqual(t.cols["calc"].volume_l, D("6486"))

    def test_fact_density_fallback(self):
        self.tj.add_receipt(receipt(dt("10:00"), "1000", "745.0", "12"))
        self.tj.add_measure(measure(dt("14:00"), "7500"))             # в замере плотности нет
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["fact"].density, D("745.0"))
        self.assertEqual(t.cols["fact"].temperature, D("12"))

    def test_measure_outside_shift_not_fact(self):
        self.tj.add_measure(measure(dt("07:30"), "6500"))
        self.tj.add_measure(measure(dt("21:00"), "6000"))
        t = self.calc(cfg([t92()]))[0]
        self.assertEqual(t.cols["fact"], Column())

    def test_agrees_with_stock_at(self):
        self.full_day()
        config = cfg([t92()])
        t = self.calc(config)[0]
        self.assertEqual(t.cols["fact"].volume_l, stock_at(config, self.j, self.tj, {TECH}, 1, E))
        self.assertEqual(t.cols["start"].volume_l, stock_at(config, self.j, self.tj, {TECH}, 1, S))

    def gauge_cfg(self):
        c = cfg([t92()])
        c["levelgauges"] = [{"name": "Струна", "type": "strunaplus", "tanks": [{"tank": 1}]}]
        return c

    def test_non_base_measure_fact_minus_later_sale(self):
        put(self.j, "2026-10-15T09:00:00", "10")
        self.tj.add_measure(measure(dt("14:00"), "7000", base=False))
        put(self.j, "2026-10-15T15:00:00", "5")
        t = self.calc(self.gauge_cfg())[0]
        self.assertEqual(t.cols["fact"].volume_l, D("6995"))
        self.assertEqual(t.cols["calc"].volume_l, D("6485"))
        self.assertEqual(t.cols["diff"].volume_l, D("510"))

    def test_non_base_measure_later_receipt_added(self):
        self.tj.add_measure(measure(dt("14:00"), "7000", base=False))
        self.tj.add_receipt(receipt(dt("16:00"), "300"))
        t = self.calc(self.gauge_cfg())[0]
        self.assertEqual(t.cols["fact"].volume_l, D("7300"))
        self.assertEqual(t.cols["diff"].volume_l, D("500"))

    def test_non_base_measure_diff_not_zero(self):
        put(self.j, "2026-10-15T09:00:00", "10")
        self.tj.add_measure(measure(dt("14:00"), "7000", base=False))
        t = self.calc(self.gauge_cfg())[0]
        self.assertEqual(t.cols["fact"].volume_l, D("7000"))
        self.assertNotEqual(t.cols["diff"].volume_l, 0)

    def test_order_and_empty(self):
        res = self.calc(cfg([t92(number=2, fuel="АИ-95"), t92()]))
        self.assertEqual([t.number for t in res], [1, 2])
        self.assertIsInstance(res[0], TankShift)
        self.assertEqual(self.calc({}), [])

    def test_broken_record_raises(self):
        with self.assertRaises(Exception):
            self.calc(cfg([{"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": "oops"}]))


if __name__ == "__main__":
    unittest.main()
