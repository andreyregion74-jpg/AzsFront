"""Окна «Управление», «Смена» — развёрнутые с заголовком (панель задач Windows видна), не во весь экран."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QCloseEvent  # noqa: E402

from tests.qt_app import qapp  # noqa: E402
from tests.test_shift_ui import Base  # noqa: E402

app = qapp()


class NoControlWithoutShift(Base):
    def test_closed_shift_blocks_control(self):
        seen = []
        cls = type(self.menu)
        self.addCleanup(setattr, cls, "no_control", cls.__dict__["no_control"])
        cls.no_control = staticmethod(lambda parent: seen.append(parent))
        self.menu.open_workstation()
        self.assertEqual(seen, [self.menu])
        self.assertIsNone(self.menu.workstation)
        self.open_shift()
        self.menu.open_workstation()
        self.assertIsNotNone(self.menu.workstation)


class PageWindowTests(Base):
    def assert_maximized(self):
        app.processEvents()
        state = self.menu.windowState()
        self.assertTrue(state & Qt.WindowMaximized, state)
        self.assertFalse(state & Qt.WindowFullScreen, state)

    def test_workstation_maximized_not_fullscreen(self):
        self.menu.show()
        self.menu._show_workstation()
        self.assert_maximized()
        self.menu.back_to_menu()
        app.processEvents()
        self.assertFalse(self.menu.windowState() & (Qt.WindowMaximized | Qt.WindowFullScreen))

    def test_shift_page_maximized_not_fullscreen(self):
        self.menu.show()
        self.menu.open_shift_page()
        self.assert_maximized()

    def test_menu_size_same_after_pages(self):
        """После «Управления», «Смены», «Администратора» окно меню того же размера и на том же месте
        (раньше вырастало до минимального размера рабочего места)."""
        self.menu.show()
        app.processEvents()
        before, min_before = self.menu.geometry(), self.menu.minimumSizeHint()
        for opener in (self.menu._show_workstation, self.menu.open_shift_page, self.menu.open_admin_page,
                       self.menu._show_workstation):
            opener()
            app.processEvents()
            self.menu.back_to_menu()
            app.processEvents()
            self.assertEqual(self.menu.geometry(), before, opener.__name__)
            self.assertEqual(self.menu.minimumSizeHint(), min_before, opener.__name__)

    def test_stack_size_is_current_page_only(self):
        self.menu.show()
        self.menu._show_workstation()
        app.processEvents()
        ws_min = self.menu.workstation.minimumSizeHint()
        self.assertEqual(self.menu.stack.minimumSizeHint(), ws_min)
        self.menu.back_to_menu()
        self.assertEqual(self.menu.stack.minimumSizeHint(), self.menu.menu_page.minimumSizeHint())



class UserClose(QCloseEvent):
    """Крестик заголовка окна (событие от Windows, а не close() из программы)."""

    def spontaneous(self):  # noqa: D401
        return True


class TitleCloseTests(Base):
    def test_title_x_on_workstation_goes_back_to_menu(self):
        self.menu.show()
        self.menu._show_workstation()
        e = UserClose()
        self.menu.closeEvent(e)
        app.processEvents()
        self.assertFalse(e.isAccepted())                    # программа работает дальше
        self.assertIs(self.menu.stack.currentWidget(), self.menu.menu_page)
        self.assertFalse(self.menu._closed)

    def test_title_x_on_shift_page_goes_back_to_menu(self):
        self.menu.show()
        self.menu.open_shift_page()
        e = UserClose()
        self.menu.closeEvent(e)
        self.assertFalse(e.isAccepted())
        self.assertIs(self.menu.stack.currentWidget(), self.menu.menu_page)

    def test_title_x_on_menu_closes_program(self):
        self.menu.show()
        e = UserClose()
        self.menu.closeEvent(e)
        self.assertTrue(e.isAccepted())
        self.assertTrue(self.menu._closed)


if __name__ == "__main__":
    unittest.main()
