"""Окно проверки купюроприёмника и главное меню: сообщения, запрет выхода, освобождение порта."""

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QCloseEvent  # noqa: E402

from azsfront.cashin.model import BillType  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.ui import mainmenu  # noqa: E402
from azsfront.ui.cashincheck import CashinCheck  # noqa: E402
from tests.cashin_helpers import Rig  # noqa: E402
from tests.qt_app import qapp  # noqa: E402
from tests.test_shift_ui import Base, wait  # noqa: E402

app = qapp()


class CheckWindow(unittest.TestCase):
    def setUp(self):
        self.r = Rig().ready()
        self.r.svc.emulator = self.r.emu
        self.w = CashinCheck(self.r.svc, "Иванов И. И.")
        self.w.ask = lambda text: True
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.timer.stop)

    def go(self, seconds=3):
        self.r.run(seconds)
        app.processEvents()
        self.w.refresh()

    def test_accept_and_finish(self):
        self.w.start_button.click()
        self.assertFalse(self.w.start_button.isEnabled())
        self.go()
        self.w.emul_box.setCurrentText("1000")
        self.w.emul_button.click()
        self.go()
        self.assertEqual(self.w.sum_label.text(), "Внесено 1000 ₽")
        self.assertEqual(self.w.table.item(0, 3).text(), "зачтена")
        self.w.finish_button.click()
        self.go()
        self.assertIn("внесено 1000 ₽", self.w.event_label.text())
        self.assertEqual(self.r.journal.session(1)["purpose"], "test")
        self.assertTrue(self.w.start_button.isEnabled())

    def test_close_waits_for_finish(self):
        self.w.show()
        self.w.start_button.click()
        self.go()
        self.w.reject()
        self.assertTrue(self.w.isVisible())
        self.go()
        self.assertFalse(self.w.isVisible())
        self.assertFalse(self.r.svc.busy)

    def test_resolve_disputed(self):
        self.assertFalse(self.w.credit_button.isEnabled())
        self.r.journal.add_disputed(None, BillType(4, 500, "RUS"), "питание")
        self.w.refresh()
        self.w.table.selectRow(0)
        self.assertTrue(self.w.credit_button.isEnabled())
        self.w.credit_button.click()
        row = self.r.journal.bills()[0]
        self.assertEqual((row["state"], row["decided_by"]), ("credited", "Иванов И. И."))
        self.assertFalse(self.w.credit_button.isEnabled())

    def test_reset_cassette(self):
        self.r.journal.add_disputed(None, BillType(4, 500, "RUS"), "питание")
        self.w.reset_button.click()
        self.assertEqual(self.r.svc.status().cassette, 0)


class MenuTest(Base):
    def with_acceptor(self):
        cfg = {**self.menu.config, "cash_acceptor": {"driver": "ccnet", "port": "emulator"}}
        self.assertTrue(self.menu.apply_config(cfg))
        svc = self.menu.cashin
        self.addCleanup(svc.stop)
        wait(lambda: svc.ready)
        return svc

    def test_absent_by_default(self):
        self.assertIsNone(self.menu.cashin)
        self.assertIn("сохраните", self.menu.cashin_check())

    def test_apply_replaces_and_stops_old(self):
        old = self.with_acceptor()
        self.assertTrue(self.menu.apply_config({**self.menu.config, "cash_acceptor": {"driver": ""}}))
        self.assertIsNone(self.menu.cashin)
        self.assertIsNone(old._thread)
        self.assertEqual(old.status().online, False)

    def test_bad_driver_keeps_old_settings(self):
        with mock.patch.object(mainmenu.QMessageBox, "warning"):
            self.assertFalse(self.menu.apply_config({**self.menu.config, "cash_acceptor": {"driver": "xyz"}}))

    def test_busy_blocks_exit_and_settings(self):
        svc = self.with_acceptor()
        svc.start_session()
        self.assertIn(mainmenu.CASHIN_BUSY, self.menu._apply_blockers())
        e = QCloseEvent()
        with mock.patch.object(mainmenu.QMessageBox, "warning") as warn:
            self.menu.closeEvent(e)
        self.assertFalse(e.isAccepted())
        warn.assert_called_once()
        svc.finish_session()
        wait(lambda: not svc.busy)
        self.assertNotIn(mainmenu.CASHIN_BUSY, self.menu._apply_blockers())

    def test_disputed_message_until_resolved(self):
        svc = self.with_acceptor()
        self.open_shift()
        self.menu._show_workstation()
        board, clock = self.menu.workstation.board, self.menu.workstation.clock
        bid = svc.journal.add_disputed(None, BillType(4, 500, "RUS"), "питание")
        self.menu.cashin_messages()
        got = [m for m in board.active(clock()) if m.key == f"cashin:bill:{bid}"]
        self.assertEqual([m.level for m in got], [Level.RED])
        self.assertIn("500 ₽", got[0].text)
        svc.resolve(bid, False, "Иванов")
        self.menu.cashin_messages()
        self.assertFalse([m for m in board.active(clock()) if m.key.startswith("cashin:bill")])


if __name__ == "__main__":
    unittest.main()
