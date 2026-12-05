"""PDF отчётов: шрифт в пунктах, текст на весь лист."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtGui import QFont  # noqa: E402

from azsfront.reports.pdf_out import save_pdf, text_document  # noqa: E402
from tests.qt_app import qapp  # noqa: E402


class ReportsPdfTest(unittest.TestCase):
    def setUp(self):
        self.app = qapp()
        self._font = self.app.font()
        font = QFont(self._font)
        font.setPixelSize(16)                    # как в приложении: шрифт в пикселях
        self.app.setFont(font)
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        self.app.setFont(self._font)
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_font_in_points(self):
        self.assertEqual(text_document("<p>x</p>").defaultFont().pointSize(), 9)

    def test_text_fills_page(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf не установлен")
        p = Path(self.tmp) / "t.pdf"
        save_pdf("<p>" + "Длинная строка отчёта " * 12 + "</p>", p)
        with pymupdf.open(p) as pdf:
            page = pdf[0]
            # без системных шрифтов (offscreen) Qt рисует текст контурами, а не текстом — берём и то и другое
            rects = [pymupdf.Rect(b[:4]) for b in page.get_text("blocks")]
            rects += [d["rect"] for d in page.get_drawings() if d["rect"].y1 < page.rect.height * 0.8]
            self.assertTrue(rects, "на странице нет текста")
            width = max(r.x1 for r in rects) - min(r.x0 for r in rects)
            self.assertGreater(width, page.rect.width / 2)

    def test_widest_report_fits_page(self):
        """Самый широкий отчёт (детальные продажи ГСМ, 12 колонок, альбом) не обрезается справа."""
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf не установлен")
        from datetime import datetime
        from decimal import Decimal as D
        from azsfront.controller import Journal
        from azsfront.kassa.journal import PRINTED, ReceiptJournal
        from azsfront.reports.doc import is_wide
        from azsfront.reports.fuel_sales import fuel_sales_doc
        from azsfront.reports.html_out import to_html
        from azsfront.reports.period import Ctx, make_period
        from azsfront.shift.journal import ShiftJournal
        j = Journal(":memory:")
        self.addCleanup(j.close)
        sj = ShiftJournal(j)
        sh = sj.open("Иванов", "1", "2026-10-20T08:00:00")
        sj.close(sh.id, "Иванов", "1", "2026-10-20T20:00:00", True, 1)
        rj = ReceiptJournal(j)
        for i, (pay, vol, amt) in enumerate([("Наличные", "6.00", "300.00"), ("Карта", "4.00", "200.00")] * 3):
            with j.lock:
                cur = j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment,"
                                   " price) VALUES (?,?,?,?,?,?,?,?,?)",
                                   (f"2026-10-20T{9 + i:02d}:00:00",) * 2 + (1, 1, "АИ-95", vol, amt, pay, "50.00"))
                j.db.commit()
            rj.add(cur.lastrowid, 1, pay, D(amt), PRINTED)
        now = datetime(2026, 10, 23, 12, 0, 0)
        doc = fuel_sales_doc(Ctx(j, sj, {}, now, "АЗС Тест", "Иванов"), make_period(sj, 1, 1, now))
        self.assertTrue(is_wide(doc))
        p = Path(self.tmp) / "w.pdf"
        save_pdf(to_html(doc), p, True)
        with pymupdf.open(p) as pdf:
            page = pdf[0]
            rects = [pymupdf.Rect(b[:4]) for b in page.get_text("blocks")] + [d["rect"] for d in page.get_drawings()]
            self.assertTrue(rects)
            self.assertGreater(page.rect.width, page.rect.height)
            self.assertLessEqual(max(r.x1 for r in rects), page.rect.width + 0.5)
            if "SAVE_WIDE_PNG" in os.environ:
                page.get_pixmap(dpi=90).save(os.environ["SAVE_WIDE_PNG"])


if __name__ == "__main__":
    unittest.main()
