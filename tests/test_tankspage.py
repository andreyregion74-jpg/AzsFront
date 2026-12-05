"""Страница «Резервуары подробно», ручной замер, приём топлива (offscreen)."""

import os
import sys
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QPoint  # noqa: E402

from azsfront.controller import Station, default_config  # noqa: E402
from azsfront.levels.base import TankReading  # noqa: E402
from azsfront.levels.journal import Measure, TankJournal  # noqa: E402
from azsfront.levels.service import GaugeService  # noqa: E402
from azsfront.ui.tankspage import MeasureDialog, ReceiptDialog, TankLogDialog, TanksDetailPage  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402
from tests.test_gauge_service import FakeGauge  # noqa: E402
from tests.test_workstation import _journal, tearDownModule  # noqa: E402,F401

app = qapp()

TANK = {"number": 1, "fuel": "АИ-92", "capacity": 10000,
        "calibration": {"points": [[0, 0], [500, 5000], [1000, 10000]]}}
BARE = {"number": 1, "fuel": "АИ-92", "capacity": 10000}
NOW = datetime(2026, 10, 21, 12, 0, 0)


class MeasureTest(unittest.TestCase):
    def test_measure_with_calibration_computes_volume(self):
        d = MeasureDialog(TANK, D(4000), True, user="Иван")
        d.level_edit.setText("400")
        d.water_mm_edit.setText("50")
        self.assertEqual(d.volume_edit.text(), "3 500")          # 4000 л по таблице минус вода 500 л
        self.assertEqual(d.water_l_edit.text(), "500")
        d._accept()
        m = d.result()
        self.assertEqual((m.level_mm, m.water_mm, m.volume_l, m.water_l), (400, 50, D(3500), D(500)))
        self.assertEqual((m.calc_l, m.diff_l, m.base, m.user), (D(4000), D(-500), True, "Иван"))

    def test_measure_without_calibration_level_disabled(self):
        d = MeasureDialog(BARE, None, False)
        self.assertFalse(d.level_edit.isEnabled())
        self.assertFalse(d.water_mm_edit.isEnabled())
        d.volume_edit.setText("3200,5")
        d.water_l_edit.setText("10")
        d._accept()
        m = d.result()
        self.assertIsNone(m.level_mm)
        self.assertEqual((m.volume_l, m.water_l, m.base, m.diff_l), (D("3200.5"), D(10), False, None))

    def test_measure_out_of_table_asks(self):
        d = MeasureDialog(TANK, None, True)
        d.level_edit.setText("1200")
        asked = []
        with mock.patch.object(MeasureDialog, "ask_yes", staticmethod(lambda p, t: asked.append(t) or False)):
            d._accept()
        self.assertEqual(asked, ["Уровень выше таблицы (max 100 см). Записать?"])
        self.assertIsNone(d.result())
        with mock.patch.object(MeasureDialog, "ask_yes", staticmethod(lambda p, t: True)):
            d._accept()
        self.assertEqual(d.result().volume_l, D(10000))

    def test_measure_negative_temperature(self):
        d = MeasureDialog(BARE, None, True)
        d.volume_edit.setText("100")
        d.temp_edit.setText("-12,5")
        d._accept()
        self.assertEqual(d.result().temperature, D("-12.5"))

    def test_measure_requires_volume(self):
        d = MeasureDialog(TANK, None, True)
        d._accept()
        self.assertIsNone(d.result())
        self.assertTrue(d.error_label.text())


class ReceiptTest(unittest.TestCase):
    def make(self, sold=D(0), measures=()):
        it = iter(measures)
        return ReceiptDialog(TANK, NOW, lambda a, b: sold, lambda: next(it, None), user="Иван")

    def test_receipt_ttn_autofill(self):
        d = self.make()
        d.ttn_l_edit.setText("5000")
        d.ttn_density_edit.setText("745")
        d.ttn_temp_edit.setText("12")
        self.assertEqual((d.accepted_edit.text(), d.density_edit.text(), d.temp_edit.text()), ("5000", "745", "12"))
        d.accepted_edit.setText("4990")
        d.ttn_l_edit.setText("5001")
        self.assertEqual(d.accepted_edit.text(), "4990")
        d.ttn_density_edit.setText("746")
        self.assertEqual(d.density_edit.text(), "746")
        d._accept()
        r, before, after = d.result()
        self.assertEqual((r.accepted_l, r.doc_l, r.doc_density, r.density, r.temperature, r.user),
                         (D(4990), D(5001), D(746), D(746), D(12), "Иван"))
        self.assertEqual(r.started_at, NOW)
        self.assertIsNone(before)
        self.assertIsNone(after)

    def test_receipt_with_measures_accepted_formula(self):
        b = Measure(1, NOW, "и", D(2000))
        a = Measure(1, NOW, "и", D(6900))
        d = self.make(sold=D(100), measures=[b, a])
        d.ttn_l_edit.setText("4800")
        d.btn_before.click()
        self.assertEqual(d.accepted_edit.text(), "4800")            # одного замера мало
        d.btn_after.click()
        self.assertEqual(d.accepted_edit.text(), "5 000")
        self.assertIn("100", d.sold_label.text())
        d._accept()
        r, before, after = d.result()
        self.assertEqual((r.accepted_l, r.sold_l, before, after), (D(5000), D(100), b, a))
        self.assertEqual(r.at, a.at)

    def test_receipt_negative_temperature_and_fresh_sold(self):
        calls = []
        d = ReceiptDialog(TANK, NOW, lambda a, b: calls.append(b) or D(7), lambda: None)
        d.ttn_l_edit.setText("100")
        d.ttn_temp_edit.setText("-5")
        calls.clear()
        d._accept()
        r, _b, _a = d.result()
        self.assertEqual((r.temperature, r.sold_l), (D(-5), D(7)))
        self.assertEqual(calls, [r.at])                             # «продано» пересчитано до момента приёма

    def test_receipt_requires_accepted(self):
        d = self.make()
        d._accept()
        self.assertIsNone(d.result())


class PageTest(unittest.TestCase):
    def setUp(self):
        self.cfg = default_config()
        self.cfg["tanks"] = [dict(TANK, volume=3000)]
        self.cfg["levelgauges"] = []
        self.j = _journal()
        self.tj = TankJournal(self.j)
        self.rd = TankReading(tank=1, at=NOW, volume_l=D(3000), level_mm=D(300))
        self.svc = GaugeService([FakeGauge([self.rd], tanks=(1,))], self.cfg)
        self.svc.poll_once(True)
        self.toggled = []
        self.page = TanksDetailPage(self.cfg, self.svc, self.tj, 95, lambda: "Иван", self.toggled.append,
                                    set(), self.j)

    def test_table_row(self):
        t = self.page.table
        self.assertEqual(t.rowCount(), 1)
        self.assertEqual(t.item(0, 0).text(), "1")
        self.assertEqual(t.item(0, 1).text(), "АИ-92")
        self.assertEqual(t.item(0, 3).text(), "300")
        self.assertEqual(t.horizontalHeaderItem(10).text(), "Время")

    def test_page_writes_and_refreshes(self):
        self.svc.refresh = mock.Mock()
        d = self.page.make_measure_dialog(1)
        d.level_edit.setText("400")
        d._accept()
        self.svc.refresh.assert_called_once()
        ev = self.tj.events(1)
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0].volume_l, ev[0].calc_l, ev[0].diff_l, ev[0].base, ev[0].user),
                         (D(4000), D(3000), D(1000), True, "Иван"))
        self.assertEqual(self.tj.last_base(1).volume_l, D(4000))

    def test_page_receipt_writes_receipt(self):
        d = self.page.make_receipt_dialog(1)
        d.ttn_l_edit.setText("5000")
        d._accept()
        ev = self.tj.events(1)
        self.assertEqual([type(e).__name__ for e in ev], ["Receipt"])
        self.assertEqual(ev[0].accepted_l, D(5000))

    def test_refresh_error_does_not_report_not_written(self):
        self.svc.refresh = mock.Mock(side_effect=RuntimeError("x"))
        d = self.page.make_measure_dialog(1)
        d.level_edit.setText("400")
        with mock.patch("azsfront.ui.tankspage.QMessageBox.warning") as w:
            d._accept()
        w.assert_not_called()
        self.assertIsNotNone(d.result())
        self.assertEqual(len(self.tj.events(1)), 1)

    def test_page_write_error_keeps_dialog(self):
        d = self.page.make_measure_dialog(1)
        d.level_edit.setText("400")
        with mock.patch.object(self.tj, "add_measure", side_effect=RuntimeError("диск")), \
                mock.patch("azsfront.ui.tankspage.QMessageBox.warning") as w:
            d._accept()
        w.assert_called_once()
        self.assertIsNone(d.result())
        self.assertEqual(self.tj.events(1), [])

    def test_page_row_right_click_toggles_block(self):
        t = self.page.table
        pos = QPoint(5, t.rowViewportPosition(0) + 3)
        with mock.patch("azsfront.ui.tankspage.tank_block_menu", return_value=True) as menu:   # пункт меню выбран
            t.customContextMenuRequested.emit(pos)
        self.assertFalse(menu.call_args.args[0])                  # меню «Заблокировать» (не заблокирован)
        self.assertEqual(self.toggled, [1])

    def test_log_dialog_lists_events(self):
        self.tj.add_measure(Measure(1, NOW, "и", D(4000), calc_l=D(3000), diff_l=D(1000)))
        self.tj.block(1, "и", NOW)
        dlg = TankLogDialog(1, self.tj.events(1))
        self.assertEqual(dlg.table.rowCount(), 2)

    def test_workstation_opens_page_and_updates_on_reading(self):
        st = Station(self.cfg, self.j)
        w = Workstation(st, self.cfg, self.j, gauges=self.svc, tank_journal=self.tj)
        w.show()
        w.open_page("Резервуары подробно")
        body = w.overlay.body
        self.assertIsInstance(body, TanksDetailPage)
        self.assertEqual(body.table.item(0, 3).text(), "300")
        self.svc._readings[1] = TankReading(tank=1, at=NOW, volume_l=D(3500), level_mm=D(350))
        w._on_gauge("reading", self.svc.readings())
        self.assertEqual(body.table.item(0, 3).text(), "350")
        w.shutdown()
        w.close()


if __name__ == "__main__":
    unittest.main()
