"""Блок «Резервуарный парк» в окне «Смена»: кнопки резервуаров, таблица выбранного, «Внести ручной замер»."""

import os
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from test_shiftpage import Base  # noqa: E402
from azsfront.levels.journal import Measure  # noqa: E402
from azsfront.levels.shift_tanks import COLUMNS, ROWS  # noqa: E402
from azsfront.ui.shiftpage import ShiftPage  # noqa: E402
from azsfront.ui.tankspage import MeasureDialog  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

FACT = [k for k, _ in COLUMNS].index("fact")
START = [k for k, _ in COLUMNS].index("start")
VOLUME = [a for a, _ in ROWS].index("volume_l")
TIP = "Ручной замер — только в открытой смене"


class TanksBlock(Base):
    def setUp(self):
        super().setUp()
        orig = ShiftPage.__dict__["make_measure"]
        self.addCleanup(lambda: setattr(ShiftPage, "make_measure", orig))
        self.asked: list[tuple] = []

    def cell(self, row, col):
        return self.page.tanks_block.table.item(row, col).text()

    def fake_measure(self, volume=D("5000")):
        # замер строго позже открытия смены (журнал хранит секунды): часы смены уходят на 5 с вперёд
        self.menu.shift.clock_now = lambda: datetime.now() + timedelta(seconds=5)
        def make(parent, tank_cfg, calc_l, base, user, save):
            self.asked.append((int(tank_cfg["number"]), calc_l, base, user))
            m = Measure(tank=int(tank_cfg["number"]), at=self.menu.shift.clock_now(), user=user, volume_l=volume)
            save(m)                                             # как окно: запись внутри, сбой — наружу окна
            return m
        ShiftPage.make_measure = staticmethod(make)

    def test_block_lists_tanks_and_switches_caption(self):
        self.open_shift()
        b = self.page.tanks_block
        self.assertFalse(b.isHidden())
        heads = [btn.text().split("\n")[0] for btn in b.tank_buttons]
        fuels = [t["fuel"] for t in self.cfg["tanks"][:2]]
        self.assertEqual(heads[:2], [f"1 · {fuels[0]}", f"2 · {fuels[1]}"])
        self.assertTrue(b.tank_buttons[0].selected)                 # карточка как в «Управлении», выбрана первая
        self.assertEqual(b.caption.text(), f": № 1 {fuels[0]}")
        b.tank_buttons[1].click()
        self.assertEqual(b.caption.text(), f": № 2 {fuels[1]}")
        self.assertEqual(b.selected(), 2)
        self.assertFalse(b.tank_buttons[0].selected)
        self.assertEqual((b.table.rowCount(), b.table.columnCount()), (3, 7))   # уровень, объём, плотность
        self.assertEqual(self.page.btn_measure.text(), "Ручной замер топлива")

    def test_selection_kept_after_refresh(self):
        self.open_shift()
        b = self.page.tanks_block
        b.tank_buttons[1].click()
        self.page.refresh()
        self.assertEqual(b.selected(), 2)
        self.assertTrue(b.tank_buttons[1].selected)

    def test_button_shows_volume_and_share(self):
        self.open_shift()
        self.fake_measure(volume=D("5000"))
        self.page.tanks_block.btn_measure.click()
        cap = D(str(self.cfg["tanks"][0]["capacity"]))
        tail = self.page.tanks_block.tank_buttons[0].text().split("\n")[1]
        self.assertTrue(tail.startswith("5"), tail)
        self.assertTrue(tail.endswith(f"{round(D(5000) * 100 / cap)}%"), tail)

    def test_measure_in_open_shift_shows_fact(self):
        self.open_shift()
        b = self.page.tanks_block
        self.assertTrue(b.btn_measure.isEnabled())
        self.assertEqual(self.cell(VOLUME, FACT), "—")
        self.fake_measure()
        b.btn_measure.click()
        self.assertEqual(self.asked[0][0], 1)
        self.assertNotEqual(self.cell(VOLUME, FACT), "—")
        self.assertEqual(len(self.menu.tank_journal.measures_between(1, datetime.now() - timedelta(days=1),
                                                                      datetime.now() + timedelta(days=1))), 1)

    def test_closed_shift_grey_measure_and_shows_closed_shift(self):
        self.open_shift()
        self.fake_measure()
        self.page.tanks_block.btn_measure.click()
        self.page.btn_close.click()
        self.settle()
        self.assertFalse(self.menu.shift.is_open)
        b = self.page.tanks_block
        self.assertFalse(b.btn_measure.isEnabled())
        self.assertEqual(b.btn_measure.toolTip(), TIP)
        self.assertNotEqual(self.cell(VOLUME, FACT), "—")      # показана закрытая смена с её замером

    def test_failed_save_does_not_raise_and_journal_empty(self):
        self.open_shift()

        def dialog_like(parent, tank_cfg, calc_l, base, user, save):
            try:
                save(Measure(tank=1, at=self.menu.shift.clock_now(), user=user, volume_l=D("5000")))
            except sqlite3.OperationalError:
                return None                                     # окно показало «Замер не записан» и осталось
            return "unexpected"
        ShiftPage.make_measure = staticmethod(dialog_like)
        self.menu.shift.clock_now = lambda: datetime.now() + timedelta(seconds=5)
        with mock.patch.object(self.menu.tank_journal, "add_measure", side_effect=sqlite3.OperationalError("locked")):
            self.page.tanks_block.btn_measure.click()
        self.assertEqual(self.menu.tank_journal.measures_between(
            1, datetime.now() - timedelta(days=1), datetime.now() + timedelta(days=1)), [])

    def test_real_make_measure_wiring(self):
        self.open_shift()
        m = Measure(tank=1, at=datetime.now(), user="", volume_l=D("1"))
        got = {}

        def fake_exec(d):
            got["d"] = d
            d._result = m
            return 1
        with mock.patch.object(MeasureDialog, "exec", fake_exec):
            res = ShiftPage.make_measure(self.page, self.cfg["tanks"][0], None, True, "Иванов", lambda x: None)
        self.assertIs(res, m)
        self.assertIs(got["d"].parent(), self.page)
        self.assertEqual(got["d"].user, "Иванов")

    def test_no_tanks_hides_block(self):
        self.open_shift()
        self.menu.config["tanks"] = []
        self.page.refresh()
        self.assertTrue(self.page.tanks_block.isHidden())

    def test_compute_error_shows_message(self):
        self.open_shift()
        with mock.patch("azsfront.ui.shiftpage.shift_tanks", side_effect=RuntimeError("битая запись")):
            self.page.refresh()
        b = self.page.tanks_block
        self.assertTrue(b.error.text().startswith("Резервуары: "))
        self.assertIn("битая запись", b.error.text())
        self.assertFalse(b.error.isHidden())
        self.assertTrue(b.table.isHidden())
        self.assertFalse(b.btn_measure.isEnabled())
        self.page.refresh()                                     # исправилось — таблица вернулась
        self.assertTrue(b.error.isHidden())
        self.assertFalse(b.table.isHidden())


class SinceLater(Base):
    def test_tank_added_after_open_has_dash_at_start(self):
        self.open_shift()
        self.cfg["tanks"][0]["since"] = (datetime.now() + timedelta(days=1)).isoformat(timespec="seconds")
        self.page.refresh()
        b = self.page.tanks_block
        self.assertEqual(b.selected(), 1)
        self.assertEqual(b.table.item(VOLUME, START).text(), "—")


if __name__ == "__main__":
    unittest.main()
