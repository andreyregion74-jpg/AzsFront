"""Отчёты: вывод в Excel и PDF, имена файлов."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import openpyxl  # noqa: E402
from PySide6.QtGui import QPageLayout  # noqa: E402

from azsfront.reports.doc import DATETIME, LITERS, MONEY, Col, Doc, Heading, Row, Table, Text  # noqa: E402
from azsfront.reports.files import reports_dir, stem  # noqa: E402
from azsfront.reports.pdf_out import _printer, pdf_bytes, save_pdf  # noqa: E402
from azsfront.reports.xlsx_out import save_xlsx, sheet_title  # noqa: E402
from azsfront.shift.model import Shift  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

_app = qapp()


def _doc() -> Doc:
    return Doc("Выручка: [тест]/1" * 3, ["АЗС: А"], [Heading("Раздел"),
               Table([Col("Когда", DATETIME), Col("Литры", LITERS), Col("₽", MONEY)],
                     [Row(["2026-10-21T09:05:00", D("10.5"), D("650.25")], alarm=True)],
                     Row(["Итого", D("10.5"), None]))], "x")


class ReportsOutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_xlsx_numbers_and_formats(self):
        p = Path(self.tmp) / "a.xlsx"
        save_xlsx(_doc(), p)
        ws = openpyxl.load_workbook(p).active
        self.assertLessEqual(len(ws.title), 31)
        self.assertFalse(set("[]:*?/\\") & set(ws.title))
        cells = {c.value: c for row in ws.iter_rows() for c in row if c.value is not None}
        self.assertEqual(cells[10.5].number_format, "0.00")
        self.assertIsInstance(cells[650.25].value, float)
        dt = [c for v, c in cells.items() if isinstance(v, datetime)]
        self.assertTrue(dt)
        self.assertEqual(dt[0].number_format, "dd.mm.yyyy hh:mm")
        self.assertTrue(cells["Итого"].font.bold)
        self.assertTrue(cells["Литры"].font.bold)
        self.assertEqual(dt[0].font.color.rgb[-6:], "FF0000")
        self.assertTrue(ws["A1"].font.bold)

    def test_sheet_title(self):
        t = sheet_title(r"a[b]:c*d?e/f\g" * 4)
        self.assertLessEqual(len(t), 31)
        self.assertFalse(set("[]:*?/\\") & set(t))

    def test_xlsx_bad_dir(self):
        bad = Path(self.tmp) / "file"
        bad.write_text("x")
        with self.assertRaises(OSError):
            save_xlsx(_doc(), bad / "a.xlsx")

    def test_pdf_written(self):
        p = Path(self.tmp) / "sub" / "a.pdf"
        save_pdf("<html><body>Отчёт</body></html>", p)
        self.assertEqual(p.read_bytes()[:4], b"%PDF")

    def test_printer_orientation(self):
        self.assertEqual(_printer(landscape=True).pageLayout().orientation(), QPageLayout.Landscape)

    def test_pdf_orientation(self):
        """PDF (и предпросмотр листами) — A4 книжный / альбомный."""
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtPdf import QPdfDocument
        for landscape, wide in ((False, False), (True, True)):
            data = QByteArray(pdf_bytes("<p>x</p>", landscape))
            buf = QBuffer(data)
            buf.open(QIODevice.ReadOnly)
            doc = QPdfDocument()
            doc.load(buf)
            size = doc.pagePointSize(0)
            self.assertEqual(size.width() > size.height(), wide)
            self.assertAlmostEqual(min(size.width(), size.height()), 595, delta=1)     # A4

    def test_pdf_landscape_written(self):
        p = Path(self.tmp) / "l.pdf"
        save_pdf("<p>x</p>", p, landscape=True)
        self.assertEqual(p.read_bytes()[:4], b"%PDF")

    def test_pdf_replaces_existing(self):
        p = Path(self.tmp) / "a.pdf"
        p.write_bytes(b"OLD" * 1000)
        save_pdf("<p>x</p>", p)
        self.assertEqual(p.read_bytes()[:4], b"%PDF")

    def test_pdf_locked_file(self):
        p = Path(self.tmp) / "a.pdf"
        p.write_bytes(b"OLD")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("занят")):
            with self.assertRaises(OSError):
                save_pdf("<p>x</p>", p)
        self.assertEqual(p.read_bytes(), b"OLD")

    def test_xlsx_blank_rows_between_sections(self):
        t = Table([Col("A")], [Row(["x"])])
        doc = Doc("T", ["h1"], [Heading("H1"), t, Heading("H2"), Text(["t1"]), t, Text(["t2"])], "x")
        p = Path(self.tmp) / "b.xlsx"
        save_xlsx(doc, p)
        ws = openpyxl.load_workbook(p).active
        col = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
        self.assertEqual(col, ["T", "h1", None, "H1", "A", "x", None, "H2", "t1", None, "A", "x", None, "t2"])

    def test_pdf_bad_dir(self):
        bad = Path(self.tmp) / "file"
        bad.write_text("x")
        with self.assertRaises(OSError):
            save_pdf("<p>x</p>", bad / "a.pdf")

    def test_stem(self):
        s1 = Shift(1, 1, "closed", "2026-10-21T08:00:00", "", "", closed_at="2026-10-21T20:00:00")
        s3 = Shift(3, 3, "open", "2026-10-22T08:00:00", "", "")
        self.assertEqual(stem("Движение ГСМ", s1, s1, datetime(2026, 10, 23)),
                         "Движение ГСМ №1 21_10_2026 08_00 — 21_10_2026 20_00")
        self.assertEqual(stem("Выручка и наличные", s1, s3, datetime(2026, 10, 22, 9, 30)),
                         "Выручка и наличные №1–3 21_10_2026 08_00 — 22_10_2026 09_30")

    def test_reports_dir_relative(self):
        self.assertEqual(reports_dir({"shift": {"reports_dir": "r"}}, Path("C:/a/config.json")), Path("C:/a/r"))


if __name__ == "__main__":
    unittest.main()
