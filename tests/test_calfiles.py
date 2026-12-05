import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

import openpyxl

from azsfront.levels.calibration import CalibrationError, check
from azsfront.levels.calfiles import (FILE_FILTERS, KIND_CM, KIND_STRUNA, KIND_XLSX, load_points,
                                      save_txt_cm, save_txt_struna, save_xlsx)

DATA = Path(__file__).parent / "data"
P = [(0, D(0)), (10, D(15)), (20, D("31.5")), (2150, D(11563))]
P2 = [(0, D(0)), (50, D(100)), (100, D(260))]


class CalFilesTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = Path(self._td.name)

    def tmp(self, text, enc):
        p = self.tmpdir / "in.txt"
        p.write_bytes(text.encode(enc))
        return p

    def test_user_file(self):
        pts = load_points(DATA / "graduirovka_rez1.txt")
        self.assertEqual(len(pts), 216)
        self.assertEqual(pts[0], (0, D(0)))
        self.assertEqual(pts[1], (10, D(15)))
        self.assertEqual(pts[-1], (2150, D(11563)))
        self.assertEqual([r for r in check(pts, D(11563), D(2150)) if r.kind == "error"], [])

    def test_utf8_bom_commas_semicolon_header(self):
        p = self.tmp("Уровень;Объём\r\n0;0\r\n1,5;12,25\r\n\r\n3;30\r\n", "utf-8-sig")
        self.assertEqual(load_points(p), [(0, D(0)), (15, D("12.25")), (30, D(30))])

    def test_struna_mm(self):
        self.assertEqual(load_points(self.tmp("0\t0\n10\t15\n", "cp1251"), KIND_STRUNA), [(0, D(0)), (10, D(15))])

    def test_three_numbers_is_error(self):
        with self.assertRaisesRegex(CalibrationError, "строка 2"):
            load_points(self.tmp("0 0\n1 2 3\n", "cp1251"))

    def test_too_few(self):
        with self.assertRaises(CalibrationError):
            load_points(self.tmp("Резервуар 1\n0 0\n", "cp1251"))

    def test_txt_cm_roundtrip(self):
        out = self.tmpdir / "r.txt"
        save_txt_cm(out, 1, P)
        self.assertTrue(out.read_bytes().startswith("Резервуар 1\r\n".encode("cp1251")))
        self.assertEqual(load_points(out), P)

    def test_struna_roundtrip(self):
        out = self.tmpdir / "s.txt"
        save_txt_struna(out, P)
        self.assertEqual(load_points(out, KIND_STRUNA), P)

    def test_xlsx_roundtrip_two_sheets(self):
        out = self.tmpdir / "g.xlsx"
        save_xlsx(out, [dict(number=1, fuel="АИ-92", points=P, file="a.txt"),
                        dict(number=2, fuel="ДТ", points=P2, file="")])
        self.assertEqual(openpyxl.load_workbook(out).sheetnames, ["Резервуар 1", "Резервуар 2"])
        self.assertEqual(load_points(out), P)

    def test_filters(self):
        self.assertEqual([k for _, k in FILE_FILTERS], [KIND_CM, KIND_STRUNA, KIND_XLSX])


if __name__ == "__main__":
    unittest.main()
