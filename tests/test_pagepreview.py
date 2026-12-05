"""Предпросмотр отчёта листами A4 (`PagePreview`): страницы как при печати, масштаб, очистка."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtPdfWidgets import QPdfView  # noqa: E402

from azsfront.ui.pagepreview import PagePreview  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
ONE = "<html><body><p>Сменный отчёт № 1</p></body></html>"
TWO = "<html><body>" + "".join(f"<p>строка {i}</p>" for i in range(200)) + "</body></html>"


class PagePreviewTest(unittest.TestCase):
    def view(self):
        v = PagePreview()
        self.addCleanup(v.deleteLater)
        v.resize(800, 600)
        return v

    def test_pages_as_printed(self):
        v = self.view()
        v.set_html(ONE)
        self.assertEqual(v.page_count(), 1)
        self.assertIn("Сменный отчёт № 1", v.toPlainText())
        v.set_html(TWO)
        self.assertGreaterEqual(v.page_count(), 2)

    def test_orientation(self):
        v = self.view()
        v.set_html(ONE)
        self.assertFalse(v.is_landscape())
        v.set_html(ONE, landscape=True)
        self.assertTrue(v.is_landscape())

    def test_zoom_buttons(self):
        v = self.view()
        v.set_html(ONE)
        v.btn_whole.click()
        self.assertEqual(v.sheet.zoomMode(), QPdfView.ZoomMode.FitInView)
        v.btn_width.click()
        self.assertEqual(v.sheet.zoomMode(), QPdfView.ZoomMode.FitToWidth)
        before = v.sheet.zoomFactor()
        v.btn_plus.click()
        self.assertGreater(v.sheet.zoomFactor(), before)
        v.btn_minus.click()
        v.btn_minus.click()
        self.assertLess(v.sheet.zoomFactor(), before)

    def test_clear(self):
        v = self.view()
        v.set_html(ONE)
        v.clear()
        self.assertEqual(v.page_count(), 0)
        self.assertEqual(v.toPlainText(), "")
        self.assertEqual(v.html(), "")


if __name__ == "__main__":
    unittest.main()
