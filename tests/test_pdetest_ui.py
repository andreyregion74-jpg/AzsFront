"""Окно тестера PDE на встроенном имитаторе: поиск, доза с подбором кода, стоп, отключение."""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from qt_app import qapp  # noqa: E402
from azsfront.pdetest import core, ui  # noqa: E402


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.app = qapp()
        wait, core.ACCEPT_WAIT_S = core.ACCEPT_WAIT_S, 0.15
        self.addCleanup(setattr, core, "ACCEPT_WAIT_S", wait)
        self.w = ui.PdeTestWindow()
        self.addCleanup(self.close)
        self.w._set_port(ui.EMULATOR)
        self.w.timeout.setValue(50)
        self.w.show_raw.setChecked(True)
        self.w.connect_line()
        self.w.last.setValue(12)
        self.w.toggle_scan()
        self.wait(lambda: list(self.w.pumps) == [2, 5, 11] and not self.w.tester.scanning)

    def close(self):
        if self.w.worker:
            self.w.worker.quit()
            self.w.worker.join(5)

    def wait(self, cond, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            if cond():
                return
            time.sleep(0.01)
        self.fail("не дождались: " + self.w.log.toPlainText()[-600:])

    def test_dose_with_code_search_then_stop(self):
        w = self.w
        w.table.selectRow(1)
        w.emu_nozzle(2)
        self.wait(lambda: w.pumps[5].state == "кран снят")
        w.start_dose()
        self.wait(lambda: w.pumps[5].state == "налив")
        self.assertEqual(w.pumps[5].codes, {2: ui.EMU_CODES[2]})
        self.assertFalse(w.btn_start.isEnabled())
        self.assertFalse(w.btn_scan.isEnabled())
        w.stop_pump()
        self.wait(lambda: not w.pumps[5].busy)
        self.assertEqual(w.selected(), 5)
        self.assertIn("налив окончен", w.log.toPlainText())
        self.assertIn("A0000200050004", w.log.toPlainText())        # обмен виден в журнале
        w.btn_totals.click()
        self.wait(lambda: "Рукав 2" in w.totals.text())

    def test_disconnect_clears_dose_and_allows_reconnect(self):
        w = self.w
        w.emu_nozzle(1)
        self.wait(lambda: w.pumps[2].state == "кран снят")
        w.start_dose()
        self.wait(lambda: w.pumps[2].state == "налив")
        emu = w.emu
        w.disconnect_line()
        self.wait(lambda: w.worker is None)
        self.assertNotEqual(emu.nozzles[2].state, "3")
        self.assertEqual(w.table.rowCount(), 0)
        self.assertTrue(w.btn_connect.isEnabled())

    def test_bad_port_reports(self):
        w = self.w
        w.disconnect_line()
        self.wait(lambda: w.worker is None)
        w.port.setEditText("COM251")
        w.connect_line()
        self.wait(lambda: w.worker is None)
        self.assertIn("связь прервана", w.log.toPlainText())


if __name__ == "__main__":
    unittest.main()
