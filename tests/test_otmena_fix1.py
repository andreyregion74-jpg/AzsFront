"""Правки ревью «Отменить заказ»: заказ не должен застревать на посту невидимым или неотменяемым."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


import azsfront.ui.workstation as wsmod  # noqa: E402
from azsfront.bases import load_bases  # noqa: E402
from azsfront.controller import Journal, Nozzle, Order, Station, default_config  # noqa: E402
from azsfront.messages import MessageBoard, check_station  # noqa: E402
from azsfront.protocols.common import NozzleStatus, PresetKind, ProtocolError, Rejected, State  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.pages import HELP_TEXT  # noqa: E402
from azsfront.ui.postmodel import PostColor, post_view  # noqa: E402
from azsfront.ui.postpanel import PostPanel  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402

from test_workstation_fixes import Base, Clock  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


def make(mode="auto"):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": mode}
    st = Station(cfg, Journal(":memory:"), clock=clock)
    st.retry_pause = 0
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock, cfg


def broken_totals(nz):
    def dead(addr):
        raise ProtocolError("нет ответа")
    nz.line.driver.totals = dead


class SentOrderOnIdlePump(unittest.TestCase):
    """2.0: колонка сама сняла разрешение (таймаут, перезагрузка) — «Сброс» отвечает CAN, заказ не должен залипнуть."""

    def setUp(self):
        self.st, self.clock, _ = make()
        self.addCleanup(self.st.journal.close)
        self.nz = self.st.find(1, 2)                         # АИ-95
        self.st.preset(self.nz, PresetKind.MONEY, Decimal(500))
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.AUTHORIZED)
        self.emu = self.nz.line.emulator.nozzles[self.nz.addr]
        self.emu.state = "0"                                 # колонка «забыла» дозу
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.IDLE)

    def test_counter_unchanged_drops_order(self):
        self.st.cancel(self.nz)
        self.assertIsNone(self.nz.order)
        self.assertEqual(self.st.journal.recent(), [])
        self.st.preset(self.nz, PresetKind.MONEY, Decimal(300))   # пост свободен
        self.assertEqual(self.nz.order.value, 300)

    def test_counter_moved_journals_by_counter(self):
        self.emu.total_l += Decimal("3.00")
        self.st.cancel(self.nz)
        self.assertIsNone(self.nz.order)
        rows = self.st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal("3.00"))
        self.assertEqual(rows[0]["payment"], "наличные")

    def test_counter_unknown_keeps_order_unverified(self):
        broken_totals(self.nz)
        with self.assertRaises(ProtocolError) as cm:
            self.st.cancel(self.nz)
        self.assertIn("не подтвержд", str(cm.exception))
        self.assertIsNotNone(self.nz.order)
        self.assertTrue(self.nz.order.unverified)
        self.assertEqual(self.st.journal.recent(), [])

    def test_unverified_confirmed_drops_with_audit_row(self):
        broken_totals(self.nz)
        with self.assertRaises(ProtocolError):
            self.st.cancel(self.nz)
        with self.assertRaises(ProtocolError):
            self.st.cancel(self.nz)                          # без подтверждения — по-прежнему не снимается молча
        self.assertIsNotNone(self.nz.order)
        self.st.cancel(self.nz, False, True)                 # оператор: «Да, снять заказ»
        self.assertIsNone(self.nz.order)
        rows = self.st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["volume"]), 0)
        self.assertEqual(rows[0]["counter_check"], "не подтверждено")
        self.assertEqual(rows[0]["payment"], "наличные")


class AskUnverified:
    def __init__(self, test, answer):
        self.asked = []
        old = Workstation.ask_unverified
        Workstation.ask_unverified = staticmethod(lambda parent, nz: self.asked.append(nz) or answer)
        test.addCleanup(setattr, Workstation, "ask_unverified", old)


class UnverifiedUi(Base):
    def unverified(self):
        nz = self.order()
        self.start(nz)
        nz.line.emulator.nozzles[nz.addr].state = "0"
        self.st.poll_once()
        broken_totals(nz)
        with self.assertRaises(ProtocolError):
            self.st.cancel(nz)
        self.assertTrue(nz.order.unverified)
        self.w.refresh()
        return nz

    def test_no_keeps_order(self):
        ask = AskUnverified(self, False)
        nz = self.unverified()
        self.w.panel.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertEqual(ask.asked, [nz])
        self.assertIsNotNone(nz.order)
        self.assertEqual(self.st.journal.recent(), [])

    def test_yes_drops_with_audit_row(self):
        ask = AskUnverified(self, True)
        nz = self.unverified()
        self.w.panel.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertEqual(ask.asked, [nz])
        self.assertIsNone(nz.order)
        self.assertEqual(self.st.journal.recent()[0]["counter_check"], "не подтверждено")


class StaleAwaiting(unittest.TestCase):
    def setUp(self):
        self.st, self.clock, self.cfg = make()
        self.addCleanup(self.st.journal.close)

    def test_awaiting_without_order_is_not_an_operation(self):
        nz = self.st.find(1, 1)
        nz.awaiting = True
        self.assertEqual(wsmod.active_operations(self.st), [])

    def test_finish_with_nothing_to_close_clears_awaiting(self):
        nz = self.st.find(1, 1)
        nz.awaiting = True
        self.assertIsNone(self.st.finish(nz))
        self.assertFalse(nz.awaiting)

    def test_auto_reads_order_once(self):
        nz = self.st.find(1, 1)
        order = Order(PresetKind.MONEY, Decimal(500), nz.price)
        reads = []

        class Flaky(Nozzle):                                 # «Отменить заказ» снял заказ посреди _auto
            @property
            def order(self):
                reads.append(1)
                return order if len(reads) == 1 else None

            @order.setter
            def order(self, v):
                pass
        nz.__class__ = Flaky
        try:
            st = NozzleStatus(State.STOPPED, volume=Decimal(2))
            self.st.finish = lambda n: None
            self.st._auto(nz, NozzleStatus(State.FUELING), st)     # не падает AttributeError
        finally:
            nz.__class__ = Nozzle


class PostViewShowsOrder(unittest.TestCase):
    def setUp(self):
        self.st, _, self.cfg = make("confirm")
        self.addCleanup(self.st.journal.close)
        self.bases = load_bases(self.cfg)
        self.n1, self.n2 = self.st.find(1, 1), self.st.find(1, 2)       # АИ-92, АИ-95
        self.n2.order = Order(PresetKind.MONEY, Decimal(500), self.n2.price, held=True)

    def view(self):
        return post_view(1, [self.n1, self.n2], False, False, self.bases)

    def test_offline_keeps_order(self):
        self.n1.status = NozzleStatus(State.OFFLINE)          # без связи другой пистолет — пост по заказу
        v = self.view()
        self.assertEqual((v.color, v.order, v.fuel, v.problem), (PostColor.IDLE, "500 ₽", "АИ-95",
                                                                 "заказ не отправлен — «Пуск» · пист. 1: нет связи"))
        self.n2.status = NozzleStatus(State.OFFLINE)          # без связи все — чёрный, заказ виден
        v = self.view()
        self.assertEqual(v.color, PostColor.OFFLINE)
        self.assertEqual(v.order, "500 ₽")
        self.assertEqual(v.fuel, "АИ-95")

    def test_fault_keeps_order(self):
        self.n1.status = NozzleStatus(State.ERROR, error="авария")
        v = self.view()
        self.assertEqual(v.color, PostColor.FAULT)
        self.assertEqual(v.order, "500 ₽")
        self.assertEqual(v.fuel, "АИ-95")

    def test_dose_set_shows_ordered_fuel_not_lifted(self):
        self.n1.status = NozzleStatus(State.CALLING, nozzle_up=True)
        v = self.view()
        self.assertEqual(v.color, PostColor.WRONG_FUEL)         # снят пистолет другого топлива: красный
        self.assertEqual(v.order, "500 ₽")
        self.assertEqual(v.fuel, "АИ-95")

    def test_cancel_prefers_nozzle_with_order(self):
        self.n1.status = NozzleStatus(State.STOPPED, volume=Decimal(1))
        panel = PostPanel(self.st, self.st.journal)
        self.assertIs(panel.cancel_order_nozzle(1), self.n2)
        self.n2.order = None
        self.assertIs(panel.cancel_order_nozzle(1), self.n1)


class Texts(unittest.TestCase):
    def test_help_spacing(self):
        self.assertIn("Ctrl+F9 — блокировать", HELP_TEXT)

    def test_unverified_message_names_button(self):
        st, _, _ = make()
        self.addCleanup(st.journal.close)
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        nz.order.unverified = True
        board = MessageBoard()
        from datetime import datetime
        check_station(board, st, datetime.now(), 0.0, 30)
        text = next(m.text for m in board.active(0.0) if m.key == "reset:3")
        self.assertIn("нажмите «Отменить заказ»", text)


class FuelingRaces(unittest.TestCase):
    def setUp(self):
        self.st, self.clock, _ = make()
        self.addCleanup(self.st.journal.close)
        self.nz = self.st.find(1, 1)
        self.st.preset(self.nz, PresetKind.MONEY, Decimal(500))
        self.nz.line.emulator.lift(self.nz.addr)
        self.clock.t += 2
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.FUELING)

    def test_fuel_started_after_ui_check(self):
        with self.assertRaises(Rejected) as cm:
            self.st.cancel(self.nz)                          # окно видело «доза задана», вопроса не было
        self.assertIn("начался налив — нажмите «Отменить заказ» ещё раз", str(cm.exception))

    def test_poll_retried_before_still_fueling(self):
        real = self.nz.line.driver.poll
        stale = [2]
        stopped = [False]

        def lagging(addr):                                   # колонка ещё пару опросов отвечает «налив»
            st = real(addr)
            if stale[0] > 0 and addr == self.nz.addr and stopped[0] and st.state != State.FUELING:
                stale[0] -= 1
                return NozzleStatus(State.FUELING, nozzle_up=True, volume=st.volume)
            return st
        self.nz.line.driver.poll = lagging
        real_stop = self.nz.line.driver.stop

        def stop(addr):
            real_stop(addr)
            stopped[0] = True
        self.nz.line.driver.stop = stop
        self.st.cancel(self.nz, True)
        self.assertIsNone(self.nz.order)
        self.assertEqual(len(self.st.journal.recent()), 1)


class ExitMessageAndMenu(Base):
    def exit_text(self, w=None):
        w = w or self.w
        return next((m.text for m in w.board.active(w.clock()) if m.key == "exit"), "")

    def test_exit_message_follows_operations(self):
        self.order(1)
        self.order(3)
        self.w.btn_exit.click()
        self.assertEqual(self.exit_text(), "Выход невозможен: ТРК 1 — заказ; ТРК 3 — заказ")
        self.st.cancel(self.st.find(3, 1))
        self.w.tick()
        self.assertEqual(self.exit_text(), "Выход невозможен: ТРК 1 — заказ")

    def test_main_menu_uses_shared_function(self):
        old = wsmod.active_operations
        wsmod.active_operations = lambda station, receipts=None: ["ТРК 9 — приём"]
        self.addCleanup(setattr, wsmod, "active_operations", old)
        m = MainMenu(self.st, self.cfg, self.st.journal, Path(os.devnull))
        self.addCleanup(m.gauges.stop)
        m.show()
        m.close()
        self.assertTrue(m.isVisible())
        self.assertEqual(self.exit_text(m.workstation), "Выход невозможен: ТРК 9 — приём")
        self.assertEqual(self.w.active_operations(), ["ТРК 9 — приём"])
        wsmod.active_operations = old
        m.close()
        self.assertFalse(m.isVisible())


class SentOrderNoLink(unittest.TestCase):
    """Нет связи / неисправность: доза может оставаться на ТРК — заказ не снимается ни по суммарнику, ни по «Да»."""

    def setUp(self):
        self.st, self.clock, _ = make()
        self.addCleanup(self.st.journal.close)
        self.nz = self.st.find(1, 2)
        self.st.preset(self.nz, PresetKind.MONEY, Decimal(500))
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.AUTHORIZED)
        self.drv = self.nz.line.driver
        self.real = {n: getattr(self.drv, n) for n in ("poll", "cancel", "totals")}

    def cut_link(self):
        addr = self.nz.addr
        for name, fn in self.real.items():
            def dead(a, *rest, fn=fn):
                if a == addr:
                    raise OSError("порт не отвечает")
                return fn(a, *rest)
            setattr(self.drv, name, dead)

    def restore_link(self):
        for name, fn in self.real.items():
            setattr(self.drv, name, fn)

    def test_offline_refused_then_dropped_after_link_returns(self):
        self.cut_link()
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.OFFLINE)
        for confirm in (False, True):                        # и «Да» оператора не снимает
            with self.assertRaises(Rejected) as cm:
                self.st.cancel(self.nz, False, confirm)
            self.assertIn("нет связи с колонкой", str(cm.exception))
            self.assertIsNotNone(self.nz.order)
        self.assertEqual(self.st.journal.recent(), [])
        self.restore_link()
        self.nz.line.emulator.nozzles[self.nz.addr].state = "0"   # связь вернулась, колонка свободна
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.IDLE)
        self.st.cancel(self.nz)
        self.assertIsNone(self.nz.order)
        self.assertEqual(self.st.journal.recent(), [])

    def test_failed_poll_refused_even_if_last_status_idle(self):
        self.nz.line.emulator.nozzles[self.nz.addr].state = "0"
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.IDLE)
        self.cut_link()                                      # опрос в момент отмены не прошёл
        with self.assertRaises(Rejected) as cm:
            self.st.cancel(self.nz, False, True)
        self.assertIn("нет связи с колонкой", str(cm.exception))
        self.assertIsNotNone(self.nz.order)

    def test_fault_refused(self):
        self.drv.poll = lambda a: (NozzleStatus(State.ERROR, error="авария") if a == self.nz.addr
                                   else self.real["poll"](a))
        self.st.poll_once()
        with self.assertRaises(Rejected) as cm:
            self.st.cancel(self.nz, False, True)
        self.assertIn("колонка неисправна", str(cm.exception))
        self.assertIsNotNone(self.nz.order)

    def test_negative_counter_is_not_zero_proven(self):
        emu = self.nz.line.emulator.nozzles[self.nz.addr]
        emu.state = "0"
        self.st.poll_once()
        emu.total_l -= Decimal(1)
        with self.assertRaises(ProtocolError):
            self.st.cancel(self.nz)
        self.assertIsNotNone(self.nz.order)
        self.assertTrue(self.nz.order.unverified)


class MenuUsesWorkstationOperations(Base):
    def test_menu_asks_existing_workstation(self):
        m = MainMenu(self.st, self.cfg, self.st.journal, Path(os.devnull))
        self.addCleanup(m.gauges.stop)
        m.show()
        m._show_workstation()
        m.workstation.active_operations = lambda: ["Магазин — корзина"]    # будущее расширение
        m.close()
        self.assertTrue(m.isVisible())
        exit_text = next(x.text for x in m.workstation.board.active(m.workstation.clock()) if x.key == "exit")
        self.assertEqual(exit_text, "Выход невозможен: Магазин — корзина")
        del m.workstation.active_operations
        m.close()
        self.assertFalse(m.isVisible())


if __name__ == "__main__":
    unittest.main()
