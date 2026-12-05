"""Второе окно не выходит за край экрана, даже если рабочее место выше экрана."""
import unittest

from PySide6.QtWidgets import QLabel, QWidget

from tests.qt_app import qapp  # noqa: E402  (offscreen до импорта окон)

from azsfront.ui.overlay import Overlay  # noqa: E402

app = qapp()


class OverlayFitTests(unittest.TestCase):
    def test_overlay_clipped_to_screen(self):
        host = QWidget()
        self.addCleanup(host.close)
        screen = host.screen().geometry()
        host.setGeometry(screen.x(), screen.y(), screen.width(), screen.height() + 200)   # выше экрана
        host.show()
        app.processEvents()
        ov = Overlay(host)
        ov.open("Продажи", QLabel("страница"))
        app.processEvents()
        bottom = ov.mapToGlobal(ov.rect().bottomLeft()).y()
        self.assertLessEqual(bottom, screen.bottom())
        self.assertEqual(ov.width(), host.width())

    def test_overlay_fills_host_inside_screen(self):
        host = QWidget()
        self.addCleanup(host.close)
        screen = host.screen().geometry()
        host.setGeometry(screen.x(), screen.y(), screen.width() // 2, screen.height() // 2)
        host.show()
        app.processEvents()
        ov = Overlay(host)
        ov.open("Продажи", QLabel("страница"))
        self.assertEqual(ov.geometry(), host.rect())


if __name__ == "__main__":
    unittest.main()
