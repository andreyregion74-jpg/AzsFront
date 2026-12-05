"""«Отменить заказ» всегда освобождает пост (налитое — в журнал) и запрет выхода из «Управления» при активных операциях."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt  # noqa: E402

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind, ProtocolError, State  # noqa: E402
from azsfront.ui.pages import HELP_TEXT  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402

from test_workstation_fixes import Base, Clock, keys  # noqa: E402


class AskCancel:
    """Подменить вопрос «Остановить налив и отменить заказ?» ответом answer; вопросы складываются в asked."""

    def __init__(self, test, answer: bool):
        self.asked = []
        old = Workstation.ask_cancel
        Workstation.ask_cancel = staticmethod(lambda parent, nz: self.asked.append(nz) or answer)
        test.addCleanup(setattr, Workstation, "ask_cancel", old)


class CancelOrderButton(Base):
    def red(self):
        return {m.key: m.text for m in self.w.board.active(self.w.clock())}

    def fueling(self, pump=1):
        nz = self.order(pump)
        self.start(nz)
        nz.line.emulator.lift(nz.addr)
        self.run_for(2)
        self.assertEqual(nz.status.state, State.FUELING)
        return nz

    def test_button_text_and_hint(self):
        b = self.w.panel.btn_cancel_order
        self.assertEqual(b.text(), "Отменить заказ")
        self.assertIn("журнал", b.toolTip())
        self.assertIn("Отменить заказ", HELP_TEXT)

    def test_disabled_without_order_and_nothing_to_close(self):
        self.w.select(2)
        self.assertFalse(self.w.panel.btn_cancel_order.isEnabled())

    def test_held_order_frees_post_without_commands(self):
        p = self.w.panel
        nz = self.order()
        sent = []
        drv = nz.line.driver
        for name in ("preset", "cancel", "stop"):
            orig = getattr(drv, name)
            setattr(drv, name, lambda *a, n=name, o=orig: (sent.append(n), o(*a))[1])
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.w.refresh()
        self.assertIsNone(nz.order)
        self.assertEqual(sent, [])
        self.assertTrue(p.btn_order.isEnabled())

    def test_authorized_without_fuel_frees_post(self):
        p = self.w.panel
        nz = self.order()
        self.start(nz)
        self.assertTrue(p.btn_cancel_order.isEnabled())
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.run_for(1)
        self.assertIsNone(nz.order)
        self.assertEqual(self.st.journal.recent(), [])
        self.assertEqual(nz.status.state, State.IDLE)
        self.assertTrue(p.btn_order.isEnabled())

    def test_fueling_yes_stops_journals_and_frees_post(self):
        p = self.w.panel
        ask = AskCancel(self, True)
        nz = self.fueling()
        self.w.refresh()
        self.assertTrue(p.btn_cancel_order.isEnabled())
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertEqual(ask.asked, [nz])
        self.assertIsNone(nz.order)
        self.assertNotIn(1, self.st.blocked)                 # «Отменить заказ» пост не блокирует
        rows = self.st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payment"], "наличные")
        self.assertEqual(Decimal(rows[0]["prepaid"]), Decimal(500))
        poured = Decimal(rows[0]["volume"])
        self.assertGreater(poured, 0)
        total = nz.line.emulator.nozzles[nz.addr].total_l
        self.run_for(2)
        self.assertNotEqual(nz.status.state, State.FUELING)  # колонка остановлена
        self.assertEqual(nz.line.emulator.nozzles[nz.addr].total_l, total)    # и не льёт дальше
        nz.line.emulator.hang(nz.addr)
        self.run_for(1)
        self.assertEqual(len(self.st.journal.recent()), 1)  # налитое записано один раз
        self.assertTrue(p.btn_order.isEnabled())
        keys(self.w, Qt.Key_Return, Qt.Key_Return, "300", Qt.Key_Return)
        self.assertEqual(nz.order.value, 300)               # новый заказ принимается

    def test_fueling_no_keeps_fueling(self):
        p = self.w.panel
        ask = AskCancel(self, False)
        nz = self.fueling()
        before = nz.status.volume
        self.w.refresh()
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertEqual(ask.asked, [nz])
        self.run_for(1)
        self.assertEqual(nz.status.state, State.FUELING)
        self.assertGreater(nz.status.volume, before)
        self.assertIsNotNone(nz.order)
        self.assertEqual(self.st.journal.recent(), [])

    def test_fueling_stop_failure_keeps_order_and_red_message(self):
        p = self.w.panel
        AskCancel(self, True)
        nz = self.fueling()

        def broken(addr):
            raise ProtocolError("нет ответа")
        nz.line.driver.stop = broken
        self.w.refresh()
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertIsNotNone(nz.order)                       # заказ виден в строке поста
        self.assertIn("op:1", self.red())
        self.assertIn("нет ответа", self.red()["op:1"])
        self.assertEqual(self.st.journal.recent(), [])

    def test_underfill_journals_and_frees_post(self):
        p = self.w.panel
        nz = self.fueling()
        nz.line.emulator.hang(nz.addr)                       # повесили раньше дозы -> недолив
        self.run_for(1)
        self.assertTrue(nz.awaiting)
        self.w.refresh()
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertIsNone(nz.order)
        rows = self.st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertGreater(Decimal(rows[0]["volume"]), 0)
        self.w.refresh()
        self.assertTrue(p.btn_order.isEnabled())


class IskraResetCaughtFueling(unittest.TestCase):
    """Искра: «Сброс» отменяемой дозы застал налив (NotHeld) — продажа по суммарнику с первого нажатия."""

    def test_journal_by_counter_first_press(self):
        clock = Clock()
        cfg = default_config()
        cfg["workstation"] = {"start_mode": "auto"}
        st = Station(cfg, Journal(":memory:"), clock=clock)
        self.addCleanup(st.journal.close)
        for line in st.lines:
            line.open()
        st.poll_once()
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        emu, orig = nz.line.emulator, nz.line.driver.cancel

        def racy(addr):
            emu.lift(addr)                                   # клиент снял кран после опроса — пошёл налив
            clock.t += 2
            return orig(addr)
        nz.line.driver.cancel = racy
        st.cancel(nz)
        self.assertIsNone(nz.order)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal("3.00"))
        self.assertEqual(rows[0]["payment"], "наличные")


class ExitForbidden(Base):
    def exit_text(self):
        return next((m.text for m in self.w.board.active(self.w.clock()) if m.key == "exit"), "")

    def test_order_blocks_exit_button_and_close(self):
        got = []
        self.w.exit_requested.connect(lambda: got.append(1))
        nz = self.order()
        self.assertEqual(self.w.active_operations(), ["ТРК 1 — заказ"])
        self.w.btn_exit.click()
        self.assertEqual(got, [])
        self.assertEqual(self.exit_text(), "Выход невозможен: ТРК 1 — заказ")
        self.w.close()                                     # крестик / Alt+F4
        self.assertTrue(self.w.isVisible())
        self.w.wait_idle()                                   # исполнители операций не остановлены
        self.st.cancel(nz)
        self.w.tick()
        self.assertEqual(self.exit_text(), "")               # операций нет — сообщение снято
        self.w.btn_exit.click()
        self.assertEqual(got, [1])

    def test_fueling_named_in_message(self):
        nz = self.order()
        self.start(nz)
        nz.line.emulator.lift(nz.addr)
        self.run_for(2)
        self.assertEqual(self.w.active_operations(), ["ТРК 1 — налив"])
        self.w.btn_exit.click()
        self.assertEqual(self.exit_text(), "Выход невозможен: ТРК 1 — налив")
        self.st.stop_fuel(nz)                                # убрать за собой: налив закрыт в журнал
        self.st.poll_once()
        self.st.cancel(nz)
        self.assertEqual(self.w.active_operations(), [])

    def test_no_operations_exit_and_close_work(self):
        got = []
        self.w.exit_requested.connect(lambda: got.append(1))
        self.assertEqual(self.w.active_operations(), [])
        self.w.btn_exit.click()
        self.assertEqual(got, [1])
        self.w.close()
        self.assertFalse(self.w.isVisible())


if __name__ == "__main__":
    unittest.main()
