import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from azsfront.controller import Journal
from azsfront.levels.base import STUB_TEXT, LevelGauge, StubGauge, make_gauges
from azsfront.levels.calibration import Calibration, cylinder_points, points_to_config
from azsfront.levels.journal import Measure, TankJournal
from azsfront.levels.mathgauge import MathGauge

T0 = datetime(2026, 10, 21, 8, 0, 0)


def _tank(number, cal=True, volume=5000):
    t = {"number": number, "fuel": "АИ-92", "capacity": 10000, "volume": volume, "since": T0.isoformat()}
    if cal:
        t["calibration"] = {"points": points_to_config(cylinder_points(Decimal(10000), 2000))}
    return t


class MathGaugeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.j = Journal(Path(self.tmp.name) / "j.sqlite3")
        self.addCleanup(self.j.db.close)
        self.tj = TankJournal(self.j)

    def gauge(self, config, tanks):
        return MathGauge(config, self.j, self.tj, set(), tanks)

    def test_math_reading_with_calibration(self):
        cfg = {"tanks": [_tank(1)]}
        r = self.gauge(cfg, [1]).read()
        self.assertEqual(len(r), 1)
        cal = Calibration.from_tank(cfg["tanks"][0])
        self.assertEqual(r[0].tank, 1)
        self.assertTrue(r[0].ok)
        self.assertEqual(r[0].volume_l, Decimal(5000))
        self.assertEqual(r[0].level_mm, cal.level(Decimal(5000))[0])
        self.assertFalse(r[0].out_of_table)

    def test_water_and_mass(self):
        cfg = {"tanks": [_tank(1)]}
        self.tj.add_measure(Measure(tank=1, at=T0, user="И", volume_l=Decimal(5000), water_mm=30,
                                    density=Decimal(745), temperature=Decimal(10)))
        r = self.gauge(cfg, [1]).read()[0]
        cal = Calibration.from_tank(cfg["tanks"][0])
        wl = cal.volume(30)[0]
        self.assertEqual(r.water_mm, 30)
        self.assertEqual(r.water_l, wl)
        self.assertEqual(r.level_mm, cal.level(Decimal(5000) + wl)[0])
        self.assertEqual(r.mass_kg, (r.volume_l * Decimal(745) / 1000).quantize(Decimal("0.1")))
        self.assertEqual(r.density, Decimal(745))
        self.assertEqual(r.temperature, Decimal(10))

    def test_without_calibration_liters_only(self):
        cfg = {"tanks": [_tank(1, cal=False)]}
        self.tj.add_measure(Measure(tank=1, at=T0, user="И", volume_l=Decimal(5000), water_l=Decimal(20)))
        r = self.gauge(cfg, [1]).read()[0]
        self.assertEqual(r.volume_l, Decimal(5000))
        self.assertEqual(r.water_l, Decimal(20))
        self.assertIsNone(r.level_mm)
        self.assertIsNone(r.mass_kg)

    def test_unknown_stock_no_reading(self):
        cfg = {"tanks": [_tank(1, volume=None)]}
        self.assertEqual(self.gauge(cfg, [1]).read(), [])

    def test_make_gauges_split(self):
        cfg = {"tanks": [_tank(1), _tank(2), _tank(3)],
               "levelgauges": [{"name": "Струна", "type": "struna", "tanks": [{"tank": 1}, {"tank": 2}]}]}
        g = make_gauges(cfg, self.j, self.tj, set())
        self.assertEqual(len(g), 2)
        self.assertIsInstance(g[0], StubGauge)
        self.assertEqual((g[0].name, g[0].tanks), ("Струна", [1, 2]))
        self.assertIsInstance(g[1], MathGauge)
        self.assertEqual((g[1].name, g[1].tanks), ("математический", [3]))
        self.assertIsInstance(g[1], LevelGauge)
        rs = g[0].read()
        self.assertEqual([x.tank for x in rs], [1, 2])
        self.assertTrue(all(not x.ok and x.text == STUB_TEXT for x in rs))

    def test_poll_s_default_10(self):
        cfg = {"tanks": [_tank(1)]}
        self.assertEqual(make_gauges(cfg, self.j, self.tj, set())[0].poll_s, 10)
        cfg["levelgauges"] = [{"name": "a", "type": "math", "poll_s": 5, "tanks": [{"tank": 1}]},
                              {"name": "b", "type": "math", "poll_s": 3, "tanks": []}]
        g = make_gauges(cfg, self.j, self.tj, set())
        self.assertEqual((len(g), g[0].poll_s, g[0].tanks), (1, 3, [1]))


if __name__ == "__main__":
    unittest.main()
