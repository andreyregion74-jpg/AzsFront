"""Корзина: «Итого» сразу под строками, ниже — пустой фон; много строк — прокрутка, «Итого» видна."""

import os
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QVBoxLayout, QWidget  # noqa: E402

from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.basket import MIN_ROWS, ROW_H, TABLE_HEAD_H, Basket, OrderLine  # noqa: E402
from azsfront.ui.theme import px  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


class BasketTotalTests(unittest.TestCase):
    def make(self, height=700):
        host = QWidget()
        lay = QVBoxLayout(host)
        b = Basket()
        lay.addWidget(b)
        host.resize(600, height)
        host.show()
        app.processEvents()
        self.addCleanup(host.hide)
        return host, b

    def assert_total_under_table(self, b):
        app.processEvents()
        self.assertLessEqual(abs(b.table.geometry().bottom() - b.total.geometry().top()), 4)

    def test_total_right_under_two_rows(self):
        host, b = self.make()
        self.assert_total_under_table(b)
        self.assertLess(b.total.geometry().bottom(), b.height() - 100)     # ниже «Итого» — пустое место

    def test_total_under_one_order_line(self):
        host, b = self.make()
        b.show_order(1, "наличные", OrderLine("АИ-92", D("61.50"), PresetKind.MONEY, D(500)))
        self.assert_total_under_table(b)
        self.assertLessEqual(b.table.height(), px(TABLE_HEAD_H) + MIN_ROWS * px(ROW_H) + 6)
        self.assertIn("500,00", b.total.text())

    def test_many_rows_scroll_total_visible(self):
        host, b = self.make(height=400)
        b.set_lines("наличные", [(f"Товар {i}", "1,00", "1", "1,00") for i in range(40)])
        app.processEvents()
        self.assertTrue(b.rect().contains(b.total.geometry()))
        self.assertGreater(b.table.verticalScrollBar().maximum(), 0)
        self.assert_total_under_table(b)

    def test_large_font_recomputes(self):
        host, b = self.make()
        theme.apply_theme(host, "light", True)
        self.addCleanup(theme.apply_theme, host, "light", False)
        b.relook()
        self.assert_total_under_table(b)
        self.assertLess(b.total.geometry().bottom(), b.height() - 100)


if __name__ == "__main__":
    unittest.main()
