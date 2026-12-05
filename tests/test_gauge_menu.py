"""Служба уровнемеров в главном меню: создаётся, пересоздаётся при применении настроек, останавливается."""

import copy
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.levels.calibration import check  # noqa: E402
from azsfront.ui.mainmenu import MainMenu, demo_tanks  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


class GaugeMenu(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = demo_tanks(default_config())
        self.journal = Journal(Path(self.tmp.name) / "journal.sqlite3")
        self.menu = MainMenu(Station(self.cfg, self.journal), self.cfg, self.journal,
                             Path(self.tmp.name) / "config.json")
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.menu.gauges.stop()
        self.menu.close()
        self.journal.close()
        self.tmp.cleanup()

    def test_service_started_and_stopped_on_close(self):
        g = self.menu.gauges
        self.assertTrue(g._thread.is_alive())
        th = g._thread
        self.menu.close()
        self.assertFalse(th.is_alive())

    def test_apply_config_recreates_service_and_keeps_block(self):
        self.menu.tank_journal.block(1, "т")
        old = self.menu.gauges
        old_th = old._thread
        self.assertTrue(self.menu.apply_config(copy.deepcopy(self.cfg)))
        self.assertFalse(old_th.is_alive())
        self.assertIsNot(self.menu.gauges, old)
        self.assertTrue(self.menu.gauges._thread.is_alive())
        self.assertEqual(self.menu.station.blocked_tanks, {1})
        self.menu.station.stop()

    def test_demo_tanks_have_valid_calibration(self):
        for t in self.cfg["tanks"]:
            self.assertEqual(t["height_mm"], 2500 if t["capacity"] == 20000 else 2000)
            pts = [(h, Decimal(str(v))) for h, v in t["calibration"]["points"]]
            self.assertEqual([r for r in check(pts, Decimal(t["capacity"]), Decimal(t["height_mm"]))
                              if r.kind == "error"], [])
            self.assertTrue(t["calibration"]["loaded"])


if __name__ == "__main__":
    unittest.main()
