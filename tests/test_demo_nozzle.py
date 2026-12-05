"""Демо-режим: «Снять кран» / «Повесить кран» на имитаторе — налив, недолив, «Стоп все» руками (offscreen)."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QPushButton  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import State  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def keys(w, *seq):
    for k in seq:
        if isinstance(k, str):
            for ch in k:
                QTest.keyClick(w.basis_dialog or w.order_dialog or w, ch)
        else:
            QTest.keyClick(w.basis_dialog or w.order_dialog or w, k)
    w.wait_idle()


def real_config() -> dict:
    """Настоящие линии (COM / Ethernet). Порты не открываются: опрос не запускается."""
    cfg = default_config()
    cfg["lines"][0]["port"] = "COM98"
    cfg["lines"][1]["port"] = "tcp://127.0.0.1:1"
    return cfg


class Base(unittest.TestCase):
    cfg = None

    def setUp(self):
        self.clock = Clock()
        cfg = self.cfg() if self.cfg else default_config()     # ТРК 1-2 — АЗТ 2.0, ТРК 3 — Искра
        self.st = Station(cfg, Journal(":memory:"), clock=self.clock)
        self.w = Workstation(self.st, cfg, self.st.journal)
        self.w.resize(1280, 1024)
        self.w.show()
        app.processEvents()
        self.addCleanup(self.st.journal.close)
        self.addCleanup(close_ws, self.w)

    def texts(self):
        return {b.text() for b in self.w.findChildren(QPushButton)}


class DemoNozzle(Base):
    def setUp(self):
        super().setUp()
        for line in self.st.lines:
            line.open()
        self.st.poll_once()

    def run_for(self, seconds, step=0.5):
        t = 0.0
        while t < seconds:
            self.clock.t += step
            self.st.poll_once()
            t += step
        self.w.refresh()

    def model(self, nz):
        return nz.line.emulator.nozzles[nz.addr]

    def order_and_start(self, pump, rub="500"):
        keys(self.w, str(pump), Qt.Key_Return, Qt.Key_Return, rub, Qt.Key_Return)
        if self.w.order_dialog is not None:                 # две марки на посту — выбрать первую
            next(iter(self.w.order_dialog.fuel_buttons.values())).click()
            keys(self.w, Qt.Key_Return)
        nz = next(n for n in self.st.nozzles if n.pump == pump and n.order is not None)
        self.w.panel.btn_start.click()
        self.w.wait_idle()
        self.st.poll_once()
        self.w.refresh()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        return nz

    def test_buttons_visible_on_emulator_posts(self):
        p = self.w.panel
        for pump in (1, 2, 3):
            self.w.select(pump)
            self.assertTrue(p.btn_lift.isVisible())
            self.assertTrue(p.btn_hang.isVisible())
            self.assertTrue(p.btn_lift.isEnabled())
            self.assertFalse(p.btn_hang.isEnabled())       # всё повешено — вешать нечего
        self.w.select(0)                                    # магазин — кранов нет
        self.assertFalse(p.btn_lift.isVisible())

    def test_lift_without_order_shows_nozzle_up_then_hang(self):
        p = self.w.panel
        self.w.select(2)
        p.btn_lift.click()
        self.st.poll_once()
        nz = self.st.find(2, 1)
        self.assertTrue(self.model(nz).nozzle_up)
        self.assertEqual(nz.status.state, State.CALLING)
        self.w.refresh()
        self.assertTrue(p.btn_lift.isEnabled())            # второй кран ТРК 2 ещё висит
        self.assertTrue(p.btn_hang.isEnabled())
        p.btn_hang.click()
        self.st.poll_once()
        self.assertFalse(self.model(nz).nozzle_up)
        self.assertEqual(nz.status.state, State.IDLE)

    def test_full_fill_topaz_and_iskra(self):
        for pump, rub in ((1, "615"), (3, "695")):          # ровно 10 л АИ-92 / АИ-95 — без округления дозы
            with self.subTest(pump=pump):
                nz = self.order_and_start(pump, rub)
                self.w.panel.btn_lift.click()               # снят именно кран с заказом
                self.assertTrue(self.model(nz).nozzle_up)
                self.run_for(0.5)
                self.assertEqual(nz.status.state, State.FUELING)
                self.run_for(10)                            # 10 л при 1,5 л/с — около 7 с
                self.w.panel.btn_hang.click()
                self.run_for(1)
                self.assertIsNone(nz.order)                 # налив по дозе закрыт опросом сам
                self.assertFalse(self.model(nz).nozzle_up)
                row = self.st.journal.recent()[0]
                self.assertEqual(row["pump"], pump)
                self.assertEqual(Decimal(row["amount"]), Decimal(rub))
                self.assertEqual(Decimal(row["volume"]), Decimal(10))

    def test_underfill_by_hanging_early(self):
        for pump in (2, 3):
            with self.subTest(pump=pump):
                nz = self.order_and_start(pump, "500")
                self.w.panel.btn_lift.click()
                self.run_for(2)
                self.assertEqual(nz.status.state, State.FUELING)
                self.w.panel.btn_hang.click()               # повесили раньше дозы -> недолив
                self.run_for(1)
                self.assertTrue(nz.awaiting)
                self.assertTrue(self.w.panel.btn_resume.isEnabled())
                self.w.panel.btn_cancel_order.click()
                self.w.wait_idle()
                self.assertIsNone(nz.order)

    def test_stop_all_during_fueling_on_two_protocols(self):
        a = self.order_and_start(1, "500")
        self.w.panel.btn_lift.click()
        b = self.order_and_start(3, "500")
        self.w.panel.btn_lift.click()
        self.run_for(2)
        self.assertEqual((a.status.state, b.status.state), (State.FUELING, State.FUELING))
        self.w.panel.btn_stop_all.click()
        self.w.wait_idle()
        self.run_for(1)
        for nz in (a, b):
            self.assertNotEqual(nz.status.state, State.FUELING)
            self.assertIsNotNone(nz.order)                  # налитое ждёт «Закрыть»

    def test_ctrl_up_lifts_ctrl_down_hangs(self):
        keys(self.w, "3")
        nz = self.st.find(3, 1)
        QTest.keyClick(self.w, Qt.Key_Up, Qt.ControlModifier)
        self.assertTrue(self.model(nz).nozzle_up)
        self.assertEqual(self.w.selected, 3)               # Ctrl+стрелка — не выбор соседнего поста
        QTest.keyClick(self.w, Qt.Key_Down, Qt.ControlModifier)
        self.assertFalse(self.model(nz).nozzle_up)
        self.assertEqual(self.w.selected, 3)


class RealLines(Base):
    cfg = staticmethod(real_config)

    def test_no_emulator_controls_at_all(self):
        p = self.w.panel
        self.assertIsNone(p.btn_lift)
        self.assertIsNone(p.btn_hang)
        self.assertFalse({"Снять кран", "Повесить кран"} & self.texts())
        self.w.select(1)
        QTest.keyClick(self.w, Qt.Key_Up, Qt.ControlModifier)     # без имитатора — ничего не делает
        self.assertEqual(self.w.selected, 1)


def mixed_config() -> dict:
    cfg = default_config()
    cfg["lines"][1]["port"] = "COM98"                          # ТРК 3 — настоящая линия
    return cfg


class MixedLines(Base):
    cfg = staticmethod(mixed_config)

    def test_hidden_on_real_post(self):
        p = self.w.panel
        self.w.select(1)
        self.assertTrue(p.btn_lift.isVisible())
        self.w.select(3)
        self.assertFalse(p.btn_lift.isVisible())
        self.assertFalse(p.btn_hang.isVisible())


if __name__ == "__main__":
    unittest.main()
