import unittest
from decimal import Decimal as D

from azsfront.levels.calibration import (Calibration, CalibrationError, check, cylinder_points,
                                         points_from_config, points_to_config)

P = [(0, D(0)), (10, D(15)), (20, D(26)), (30, D(40))]


class CalibrationTests(unittest.TestCase):
    def test_volume_interpolates(self): self.assertEqual(Calibration(P).volume(15), (D("20.5"), False))
    def test_volume_exact_point(self): self.assertEqual(Calibration(P).volume(20), (D("26"), False))
    def test_level_interpolates(self): self.assertEqual(Calibration(P).level(D("33")), (D("25.0"), False))
    def test_above_table(self): self.assertEqual(Calibration(P).volume(45), (D("40"), True))
    def test_below_first_point(self): self.assertEqual(Calibration([(5, D(3)), (10, D(8))]).volume(0), (D("3"), True))
    def test_level_above_table(self): self.assertEqual(Calibration(P).level(D(50)), (D("30"), True))

    def test_errors(self):
        kinds = lambda pts: [r.kind for r in check(pts)]
        self.assertIn("error", kinds([(0, D(0))]))                          # меньше 2 точек
        self.assertIn("error", kinds([(0, D(0)), (0, D(5))]))               # уровень повторяется
        self.assertIn("error", kinds([(0, D(0)), (10, D(5)), (5, D(9))]))   # уровень не растёт
        self.assertIn("error", kinds([(0, D(0)), (10, D(9)), (20, D(5))]))  # объём уменьшается
        with self.assertRaises(CalibrationError): Calibration([(0, D(0))])

    def test_jump_warning(self):  # «лишний ноль» в приросте (решение 3)
        vols = [0, 20, 40, 60, 260, 280, 300, 320, 340, 360]
        pts = [(h, D(v)) for h, v in zip(range(0, 100, 10), vols)]
        self.assertTrue(any(r.kind == "warning" and r.row == 5 and "на см" in r.text for r in check(pts)))

    def _gain_rows(self, vols):
        pts = [(h, D(v)) for h, v in zip(range(0, 10 * len(vols), 10), vols)]
        return [r.row for r in check(pts) if r.kind == "warning" and "на см" in r.text]

    def test_dip_warning(self): self.assertEqual(self._gain_rows([0, 20, 25, 45]), [3])   # 20, 5, 20
    def test_zero_gain_middle_warning(self): self.assertEqual(self._gain_rows([0, 20, 20, 40]), [3])  # 20, 0, 20

    def test_gap_warning(self):
        pts = [(0, D(0)), (10, D(10)), (20, D(20)), (40, D(40)), (50, D(50))]
        self.assertTrue(any(r.row == 4 and "шаг" in r.text for r in check(pts)))

    def test_zero_level_volume_warning(self):
        self.assertTrue(any("нулевом" in r.text for r in check([(0, D(5)), (10, D(15))])))

    def test_capacity_and_height_warnings(self):
        texts = " ".join(r.text for r in check(P, capacity=D(100), height_mm=D(20)))
        self.assertIn("ёмкост", texts); self.assertIn("высот", texts)

    def test_cylinder_clean(self):
        pts = cylinder_points(D(10000), 2000)
        self.assertEqual(pts[0], (0, D(0))); self.assertEqual(pts[-1][0], 2000)
        self.assertLess(abs(pts[-1][1] - 10000), 1)
        self.assertEqual([r for r in check(pts, D(10000), D(2000)) if r.kind == "warning"], [])

    def test_config_roundtrip(self):
        self.assertEqual(points_from_config(points_to_config([(0, D(0)), (10, D("15.5"))])),
                         [(0, D(0)), (10, D("15.5"))])

    def test_from_tank(self):
        self.assertIsNone(Calibration.from_tank({}))
        self.assertIsNone(Calibration.from_tank({"calibration": {"points": []}}))
        c = Calibration.from_tank({"calibration": {"points": [[0, 0], [10, 15]]}})
        self.assertEqual((c.max_level_mm, c.max_volume), (10, D(15)))


if __name__ == "__main__":
    unittest.main()
