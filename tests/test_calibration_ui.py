"""Окно градуировки: загрузка с предпросмотром, замечания, проверка по таблице; страницы настроек (offscreen)."""

import os
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox  # noqa: E402

from azsfront.levels.calibration import Calibration  # noqa: E402
from azsfront.ui.settings.calibration import CalibrationChart, CalibrationDialog, PreviewDialog  # noqa: E402
from test_settings_window import Base  # noqa: E402
from test_stationcfg import new_cfg  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
DATA = Path(__file__).resolve().parent / "data" / "graduirovka_rez1.txt"


def tank(points):
    return {"number": 1, "fuel": "АИ-92", "capacity": 10000, "calibration": {"points": points}}


GOOD = [[0, 0], [100, 1000], [200, 2000], [300, 3000]]
JUMP = [[h, v] for h, v in zip(range(0, 100, 10), [0, 20, 40, 60, 260, 280, 300, 320, 340, 360])]


class DialogTests(unittest.TestCase):
    def test_load_file_preview_then_replace(self):
        d = CalibrationDialog(tank(GOOD), [])
        seen = []

        def fake_exec(dlg):
            seen.append(dlg)
            return QDialog.Accepted
        with mock.patch.object(QFileDialog, "getOpenFileName", return_value=(str(DATA), "")), \
                mock.patch.object(PreviewDialog, "exec", fake_exec):
            d.load_button.click()
        self.assertEqual(len(seen[0].points), 216)
        self.assertIn("216", seen[0].info.text())
        self.assertEqual(d.table.rowCount(), 216)
        self.assertEqual((d.table.item(215, 0).text(), d.table.item(215, 1).text()), ("215", "11563"))
        self.assertEqual(d.result_calibration()["file"], "graduirovka_rez1.txt")

    def test_preview_cancel_keeps_table(self):
        d = CalibrationDialog(tank(GOOD), [])
        with mock.patch.object(QFileDialog, "getOpenFileName", return_value=(str(DATA), "")), \
                mock.patch.object(PreviewDialog, "exec", return_value=QDialog.Rejected):
            d.load_button.click()
        self.assertEqual(d.table.rowCount(), 4)

    def test_bad_file_shows_message_table_unchanged(self):
        d = CalibrationDialog(tank(GOOD), [])
        with mock.patch.object(QFileDialog, "getOpenFileName", return_value=(str(DATA.parent / "нет.txt"), "")), \
                mock.patch.object(QMessageBox, "warning") as warn:
            d.load_button.click()
        warn.assert_called_once()
        self.assertEqual(d.table.rowCount(), 4)

    def test_remark_click_selects_row(self):
        d = CalibrationDialog(tank(JUMP), [])
        self.assertGreater(d.remarks.count(), 0)
        item = d.remarks.item(0)
        row = item.data(0x0100)                       # Qt.UserRole
        d.remarks.itemClicked.emit(item)
        self.assertEqual(d.table.currentRow(), row - 1)
        self.assertEqual(d.chart._selected, row - 1)

    def test_ok_disabled_on_error(self):
        d = CalibrationDialog(tank(GOOD), [])
        self.assertTrue(d.ok_button.isEnabled())
        d.table.item(2, 1).setText("500")             # объём уменьшился
        self.assertFalse(d.ok_button.isEnabled())
        d.table.item(2, 1).setText("2000")
        self.assertTrue(d.ok_button.isEnabled())

    def test_check_by_table(self):
        d = CalibrationDialog(tank(JUMP), [])
        d.check_level.setText("4,5")
        want = Calibration([(h, D(v)) for h, v in JUMP]).volume(45)[0]
        self.assertEqual(D(d.check_volume_out.text()), want)
        d.check_volume.setText("160")
        self.assertEqual(D(d.check_level_out.text()), Calibration([(h, D(v)) for h, v in JUMP]).level(160)[0] / 10)

    def test_check_150_cm(self):
        d = CalibrationDialog(tank(GOOD), [])
        d.check_level.setText("15")
        self.assertEqual(D(d.check_volume_out.text()), Calibration([(h, D(v)) for h, v in GOOD]).volume(150)[0])

    def test_edit_cell_converts_cm_to_mm(self):
        d = CalibrationDialog(tank(GOOD), [])
        d.table.item(1, 0).setText("10,5")
        self.assertEqual(d.result_calibration()["points"][1], [105, 1000])
        d.table.item(1, 0).setText("abc")
        self.assertEqual(d.table.item(1, 0).text(), "10.5")

    def test_add_delete_row(self):
        d = CalibrationDialog(tank(GOOD), [])
        d.add_button.click()
        self.assertEqual(d.table.rowCount(), 5)
        d.table.selectRow(0)
        d.delete_button.click()
        self.assertEqual(d.table.rowCount(), 4)

    def test_chart_point_at(self):
        c = CalibrationChart()
        c.resize(500, 400)
        c.set_points([(0, D(0)), (100, D(10)), (200, D(30))], [])
        a, b = c.point_at(0), c.point_at(2)
        self.assertLess(a.x(), b.x())
        self.assertGreater(a.y(), b.y())
        c.grab()


class PagesTests(Base):
    def test_tanks_page_button_and_water_column(self):
        w = self.make(new_cfg())
        w.open_page("tanks")
        page = w.pages["tanks"]
        self.assertFalse(page.calibration_button.isEnabled())
        page.table.selectRow(0)
        self.assertTrue(page.calibration_button.isEnabled())
        self.assertEqual(page.table.item(0, page.COL_WATER).text(), "50")
        page.table.item(0, page.COL_WATER).setText("30")
        self.assertEqual(w.cfg["tanks"][0]["water_alarm_mm"], 30)
        with mock.patch.object(CalibrationDialog, "exec", return_value=QDialog.Accepted), \
                mock.patch.object(CalibrationDialog, "result_calibration",
                                  return_value={"points": GOOD, "file": "", "loaded": "x"}):
            page.calibration_button.click()
        self.assertEqual(w.cfg["tanks"][0]["calibration"]["points"], GOOD)

    def test_gauge_page_poll_s(self):
        cfg = new_cfg()
        cfg["levelgauges"] = [{"name": "У1", "type": "math", "tanks": [{"tank": 1, "probe": 1}]}]
        w = self.make(cfg)
        w.open_page("gauge:0")
        page = w.pages["devices"].gauge_page
        self.assertEqual(page.poll.value(), 10)
        self.assertNotIn("poll_s", w.cfg["levelgauges"][0])
        page.poll.setValue(30)
        self.assertEqual(w.cfg["levelgauges"][0]["poll_s"], 30)

    def test_gauge_page_veeder_root_units(self):
        cfg = new_cfg()
        cfg["levelgauges"] = [{"name": "У1", "type": "math", "tanks": [{"tank": 1, "probe": 1}]}]
        w = self.make(cfg)
        w.open_page("gauge:0")
        page = w.pages["devices"].gauge_page
        self.assertTrue(page.units.isHidden())
        page.type_box.setCurrentIndex(page.type_box.findData("veeder_root"))
        g = w.cfg["levelgauges"][0]
        self.assertEqual((g["type"], g["port"]), ("veeder_root", "emulator"))
        self.assertFalse(page.units.isHidden())
        page.units.setCurrentIndex(page.units.findData("us"))
        self.assertEqual(g["units"], "us")
        page.type_box.setCurrentIndex(page.type_box.findData("math"))
        self.assertTrue(page.units.isHidden())


if __name__ == "__main__":
    unittest.main()
