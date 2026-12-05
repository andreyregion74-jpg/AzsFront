"""«Аварийный сброс заказа»: отправленный заказ на посту без связи — оператор вводит налитое с дисплея ТРК."""

import os
import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QDialog  # noqa: E402

import azsfront.ui.workstation as wsmod  # noqa: E402
from azsfront.bases import load_bases  # noqa: E402
from azsfront.controller import AFTER_EMERGENCY_CHECK, EMERGENCY_CHECK, Journal, Order, Station, default_config  # noqa: E402
from azsfront.protocols.common import FillResult, NozzleStatus, PresetKind, Rejected, State  # noqa: E402
from azsfront.ui.emergencydialog import EmergencyDialog  # noqa: E402
from azsfront.ui.postmodel import post_view  # noqa: E402

from test_workstation_fixes import Base, Clock  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


def make(path=":memory:"):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": "auto"}
    st = Station(cfg, Journal(path), clock=clock)
    st.retry_pause = 0
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock, cfg


class Link:
    """Обрыв связи с одним рукавом: опрос, «Сброс», останов и суммарники падают OSError."""

    def __init__(self, nz):
        self.nz, self.drv = nz, nz.line.driver
        self.real = {n: getattr(self.drv, n) for n in ("poll", "cancel", "stop", "totals")}
        self.calls: list[str] = []

    def cut(self):
        addr = self.nz.addr
        for name, fn in self.real.items():
            def dead(a, *rest, fn=fn):
                if a == addr:
                    raise OSError("порт не отвечает")
                return fn(a, *rest)
            setattr(self.drv, name, dead)

    def restore(self):
        for name, fn in self.real.items():
            def live(a, *rest, fn=fn, name=name):
                if a == self.nz.addr and name in ("cancel", "stop"):
                    self.calls.append(name)
                return fn(a, *rest)
            setattr(self.drv, name, live)


# ---------- кнопка ----------

class Button(Base):
    def sent(self):
        nz = self.order(1, "1000")
        self.start(nz)
        self.w.refresh()
        return nz

    def test_link_ok_cancel(self):
        self.sent()
        self.assertEqual(self.w.panel.btn_cancel_order.text(), "Отменить заказ")

    def test_offline_sent_emergency(self):
        nz = self.sent()
        Link(nz).cut()
        self.st.poll_once()
        self.assertEqual(nz.status.state, State.OFFLINE)
        self.w.refresh()
        b = self.w.panel.btn_cancel_order
        self.assertEqual(b.text(), "Аварийный сброс заказа")
        self.assertTrue(b.isEnabled())
        b.click()
        self.assertIsNotNone(self.w.emergency_dialog)
        self.assertIn("ТРК 1", self.w.emergency_dialog.windowTitle())
        self.w.emergency_dialog.reject()
        app.processEvents()
        self.assertIsNone(self.w.emergency_dialog)
        self.assertIsNotNone(nz.order)                       # «Отмена» — заказ остаётся

    def test_offline_held_cancel(self):
        nz = self.order(1, "1000")                           # удержанный, в линию не уходил
        Link(nz).cut()
        self.st.poll_once()
        self.w.refresh()
        self.assertEqual(self.w.panel.btn_cancel_order.text(), "Отменить заказ")
        self.w.panel.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertIsNone(self.w.emergency_dialog)
        self.assertIsNone(nz.order)

    def test_dialog_writes_and_shows_refund(self):
        nz = self.sent()
        Link(nz).cut()
        self.st.poll_once()
        self.w.refresh()
        self.w.panel.btn_cancel_order.click()
        dlg = self.w.emergency_dialog
        for ch in "9,3":
            QTest.keyClick(dlg, ch)
        QTest.keyClick(dlg, Qt.Key_Return)
        self.w.wait_idle()
        self.w.tick()
        self.assertIsNone(nz.order)
        row = self.st.journal.recent()[0]
        self.assertEqual(Decimal(row["volume"]), Decimal("9.30"))
        self.assertEqual(Decimal(row["amount"]), Decimal("571.95"))
        texts = [m.text for m in self.w.board.active(self.w.clock())]
        self.assertIn("ТРК 1: аварийный сброс — верните клиенту 428,05 ₽", texts)
        self.assertIn(1, self.st.blocked)
        self.assertIn(1, self.st.needs_check)
        self.assertEqual(self.w.posts.view_of(1).problem, "требует проверки · нет связи")
        # сообщение о возврате снимается через минуту
        self.w.tick(self.w.clock() + 30)
        self.assertTrue(self.w.board.has("emergency:1"))
        self.w.tick(self.w.clock() + 61)
        self.assertFalse(self.w.board.has("emergency:1"))

    def test_ctrl_f9_in_dialog(self):
        nz = self.sent()
        Link(nz).cut()
        self.st.poll_once()
        self.w.refresh()
        self.w.panel.btn_cancel_order.click()
        dlg = self.w.emergency_dialog
        app.processEvents()                                  # окно становится активным — его ярлык работает
        QTest.keyClick(dlg, Qt.Key_F9, Qt.ControlModifier)
        self.w.wait_idle()
        self.assertEqual(self.st.blocked, set(self.st.pumps()))
        self.w.emergency_dialog.reject()

    def test_exit_allowed_with_needs_check(self):
        nz = self.sent()
        Link(nz).cut()
        self.st.poll_once()
        self.st.emergency_close(nz, Decimal(0), Decimal(0))
        self.assertEqual(wsmod.active_operations(self.st), [])
        self.assertTrue(self.w.confirm_exit())


# ---------- окно ----------

class Dialog(unittest.TestCase):
    def setUp(self):
        self.st, _, self.cfg = make()
        self.addCleanup(self.st.journal.close)
        self.nz = self.st.find(1, 1)                         # АИ-92 по 61,50
        self.nz.order = Order(PresetKind.MONEY, Decimal(1000), Decimal("61.50"), prepaid=Decimal(1000))
        self.dlg = EmergencyDialog(None, self.nz, Decimal(1000))
        self.addCleanup(self.dlg.deleteLater)

    def type(self, text):
        for ch in text:
            QTest.keyClick(self.dlg, ch)

    def test_liters_to_money_and_refund(self):
        self.type("9,30")
        self.assertEqual(self.dlg.volume, Decimal("9.30"))
        self.assertEqual(self.dlg.amount, Decimal("571.95"))
        self.assertIn("571,95", self.dlg.field_amount.text())
        self.assertEqual(self.dlg.refund_label.text(), "Вернуть клиенту: 428,05 ₽")
        self.assertTrue(self.dlg.warn_label.isHidden())

    def test_money_to_liters(self):
        self.dlg.field_amount.clicked.emit()
        self.type("123")
        self.assertEqual(self.dlg.volume, Decimal("2.00"))
        self.assertEqual(self.dlg.amount, Decimal("123"))
        self.assertIn("2,00", self.dlg.field_liters.text())
        self.assertEqual(self.dlg.refund_label.text(), "Вернуть клиенту: 877,00 ₽")

    def test_no_fill_returns_all(self):
        self.dlg.btn_none.click()
        self.assertEqual(self.dlg.volume, 0)
        self.assertEqual(self.dlg.amount, 0)
        self.assertEqual(self.dlg.refund_label.text(), "Вернуть клиенту: 1 000,00 ₽")
        QTest.keyClick(self.dlg, Qt.Key_Return)
        self.assertEqual(self.dlg.result(), QDialog.Accepted)

    def test_over_prepaid_asks_again(self):
        asked = []
        answer = [False]
        old = EmergencyDialog.ask_over
        EmergencyDialog.ask_over = staticmethod(lambda parent, text: asked.append(text) or answer[0])
        self.addCleanup(setattr, EmergencyDialog, "ask_over", old)
        self.type("20")                                      # 1 230 ₽ > 1 000 ₽
        self.assertFalse(self.dlg.warn_label.isHidden())
        self.assertEqual(self.dlg.warn_label.text(), "Больше заказа — проверьте")
        self.assertEqual(self.dlg.refund_label.text(), "Вернуть клиенту: 0,00 ₽")
        QTest.keyClick(self.dlg, Qt.Key_Return)
        self.assertEqual(len(asked), 1)
        self.assertNotEqual(self.dlg.result(), QDialog.Accepted)
        answer[0] = True
        QTest.keyClick(self.dlg, Qt.Key_Return)
        self.assertEqual(self.dlg.result(), QDialog.Accepted)

    def test_empty_is_error(self):
        QTest.keyClick(self.dlg, Qt.Key_Return)
        self.assertEqual(self.dlg.err_label.text(),
                         "Введите налитое с дисплея ТРК или нажмите «Налива не было»")
        self.assertNotEqual(self.dlg.result(), QDialog.Accepted)

    def test_no_prepaid_no_refund_line(self):
        nz = self.st.find(1, 2)
        nz.order = Order(PresetKind.VOLUME, Decimal(20), nz.price, payment="банковская карта")
        dlg = EmergencyDialog(None, nz, None)
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg.refund_label.isHidden())
        for ch in "25":                                      # больше заказанных литров
            QTest.keyClick(dlg, ch)
        self.assertFalse(dlg.warn_label.isHidden())

    def test_escape_rejects(self):
        QTest.keyClick(self.dlg, Qt.Key_Escape)
        self.assertEqual(self.dlg.result(), QDialog.Rejected)


# ---------- запись ----------

class Close(unittest.TestCase):
    def setUp(self):
        self.st, self.clock, self.cfg = make()
        self.addCleanup(self.st.journal.close)
        self.nz = self.st.find(1, 1)
        self.st.preset(self.nz, PresetKind.MONEY, Decimal(1000), accepted=Decimal(1000))
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.AUTHORIZED)
        self.link = Link(self.nz)

    def offline(self):
        self.link.cut()
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.OFFLINE)

    def test_writes_row_and_blocks(self):
        self.offline()
        events = []
        self.st.on_event = lambda k, d: events.append(k)
        row = self.st.emergency_close(self.nz, Decimal("9.30"), Decimal("571.95"))
        self.assertIsNone(self.nz.order)
        self.assertFalse(self.nz.awaiting)
        rows = self.st.journal.recent()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["id"], row["id"])
        self.assertEqual(r["payment"], "наличные")
        self.assertEqual(r["preset_kind"], PresetKind.MONEY.value)
        self.assertEqual(Decimal(r["preset_value"]), 1000)
        self.assertEqual(Decimal(r["prepaid"]), 1000)
        self.assertEqual(Decimal(r["refund"]), Decimal("428.05"))
        self.assertEqual(Decimal(r["accepted"]), 1000)
        self.assertEqual(r["counter_check"], EMERGENCY_CHECK)
        self.assertEqual(EMERGENCY_CHECK, "аварийный сброс: данные с дисплея ТРК")
        self.assertIn(1, self.st.blocked)
        self.assertIn(1, self.st.needs_check)
        for k in ("fill", "order", "post"):
            self.assertIn(k, events)
        with self.assertRaises(Rejected):                    # пост заблокирован — нового заказа нет
            self.st.preset(self.nz, PresetKind.MONEY, Decimal(100))

    def test_zero_is_a_row_too(self):
        self.offline()
        self.st.emergency_close(self.nz, Decimal(0), Decimal(0))
        r = self.st.journal.recent()[0]
        self.assertEqual(Decimal(r["volume"]), 0)
        self.assertEqual(Decimal(r["refund"]), 1000)

    def test_link_ok_rejected(self):
        with self.assertRaises(Rejected):
            self.st.emergency_close(self.nz, Decimal(0), Decimal(0))
        self.assertIsNotNone(self.nz.order)
        self.assertEqual(self.st.journal.recent(), [])
        self.assertNotIn(1, self.st.needs_check)

    def test_link_back_before_write_rejected(self):
        self.offline()
        self.link.restore()                                  # статус ещё «нет связи», но колонка отвечает
        with self.assertRaises(Rejected):
            self.st.emergency_close(self.nz, Decimal(0), Decimal(0))
        self.assertIsNotNone(self.nz.order)
        self.assertEqual(self.st.journal.recent(), [])

    def test_held_rejected(self):
        nz = self.st.find(2, 1)
        nz.order = Order(PresetKind.MONEY, Decimal(500), nz.price, held=True)
        Link(nz).cut()
        self.st.poll_once()
        with self.assertRaises(Rejected):
            self.st.emergency_close(nz, Decimal(0), Decimal(0))
        self.assertIsNotNone(nz.order)

    def test_needs_check_survives_restart(self):
        path = Path(tempfile.mkdtemp()) / "j.sqlite"
        st, _, cfg = make(path)
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        Link(nz).cut()
        st.poll_once()
        st.emergency_close(nz, Decimal(1), Decimal("61.50"))
        st.journal.close()
        st2 = Station(cfg, Journal(path))
        self.addCleanup(st2.journal.close)
        self.assertEqual(st2.needs_check, {1})
        self.assertIn(1, st2.blocked)
        self.assertEqual(post_view(1, [n for n in st2.nozzles if n.pump == 1], True, False,
                                   load_bases(cfg), needs_check=True).problem, "требует проверки · нет связи")


class CloseMore(unittest.TestCase):
    def setUp(self):
        self.st, self.clock, self.cfg = make()
        self.addCleanup(self.st.journal.close)

    def sent(self, nz, kind, value, **kw):
        self.st.preset(nz, kind, Decimal(value), **kw)
        self.st.poll_once()
        Link(nz).cut()
        self.st.poll_once()

    def test_journal_failure_keeps_order(self):
        nz = self.st.find(1, 1)
        self.sent(nz, PresetKind.MONEY, 1000)

        def broken(*a, **kw):
            raise sqlite3.OperationalError("disk I/O error")
        self.st.journal.add = broken
        with self.assertRaises(sqlite3.OperationalError):
            self.st.emergency_close(nz, Decimal(1), Decimal("61.50"))
        self.assertIsNotNone(nz.order)                       # налитое не пропало: заказ на посту
        self.assertIn(1, self.st.blocked)

    def test_cash_liters_prepaid_value_times_price(self):
        nz = self.st.find(1, 1)                              # 61,50
        self.sent(nz, PresetKind.VOLUME, 20)
        self.assertEqual(self.st.emergency_prepaid(nz.order), Decimal("1230.00"))
        row = self.st.emergency_close(nz, Decimal(10), Decimal("615.00"))
        self.assertEqual(Decimal(row["prepaid"]), Decimal("1230.00"))
        self.assertEqual(Decimal(row["refund"]), Decimal("615.00"))
        self.assertEqual(row["cash_return"], Decimal("615.00"))

    def test_card_money_no_refund(self):
        nz = self.st.find(1, 1)
        self.sent(nz, PresetKind.MONEY, 500, payment="банковская карта")
        self.assertIsNone(self.st.emergency_prepaid(nz.order))
        dlg = EmergencyDialog(None, nz, self.st.emergency_prepaid(nz.order))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg.refund_label.isHidden())
        self.assertEqual(dlg.info["Предоплата"].text(), "нет")
        row = self.st.emergency_close(nz, Decimal(0), Decimal(0))
        self.assertIsNone(row["cash_return"])

    def test_start_all_skips_needs_check(self):
        nz = self.st.find(1, 1)
        self.sent(nz, PresetKind.MONEY, 500)
        self.st.emergency_close(nz, Decimal(0), Decimal(0))
        self.st.block(2)
        self.st.start_all()
        self.assertNotIn(2, self.st.blocked)
        self.assertIn(1, self.st.blocked)
        self.assertIn(1, self.st.needs_check)

    def test_offline_hint(self):
        nz = self.st.find(1, 1)
        self.sent(nz, PresetKind.MONEY, 500)
        self.st.emergency_close(nz, Decimal(0), Decimal(0))
        nzs = [n for n in self.st.nozzles if n.pump == 1]
        v = post_view(1, nzs, True, False, load_bases(self.cfg), needs_check=True)
        self.assertEqual(v.problem, "требует проверки · нет связи")


# ---------- связь вернулась ----------

class LinkBack(unittest.TestCase):
    def setUp(self):
        self.st, self.clock, self.cfg = make()
        self.addCleanup(self.st.journal.close)
        self.nz = self.st.find(1, 1)
        self.st.preset(self.nz, PresetKind.MONEY, Decimal(1000))
        self.st.poll_once()
        self.link = Link(self.nz)
        self.link.cut()
        self.st.poll_once()
        self.st.emergency_close(self.nz, Decimal(0), Decimal(0))
        self.events = []
        self.st.on_event = lambda k, d: self.events.append((k, d))

    def test_live_dose_reset_and_message(self):
        self.link.restore()
        self.st.poll_once()                                  # колонка снова отвечает: «разрешено», заказа нет
        self.assertEqual(self.link.calls, ["cancel"])
        kinds = [k for k, _ in self.events]
        self.assertIn("reset_sent", kinds)
        self.assertIn("link_back", kinds)
        self.st.poll_once()
        self.assertNotEqual(self.nz.status.state, State.AUTHORIZED)
        self.assertEqual(kinds.count("link_back"), 1)
        self.assertIn(1, self.st.needs_check)
        self.st.unblock(1)                                   # «Старт»
        self.assertNotIn(1, self.st.needs_check)
        self.assertNotIn(1, self.st.blocked)

    def test_fueling_without_order_stopped(self):
        self.link.restore()
        self.nz.line.emulator.lift(self.nz.addr)             # клиент начал лить по оставшейся дозе
        self.clock.t += 2
        self.nz.line.driver.poll = self.link.real["poll"]
        self.st.poll_once()
        self.assertIn(self.link.calls[0], ("stop", "cancel"))

    def test_pump_finished_fill_journaled_for_check(self):
        self.nz.line.emulator.lift(self.nz.addr)             # налив по оставшейся дозе, пока связи не было
        self.clock.t += 60                                   # имитатор отпустил всю дозу
        self.link.restore()
        for _ in range(3):
            self.st.poll_once()
        rows = self.st.journal.recent()
        self.assertEqual(len(rows), 2, rows)                # строка оператора + переданная колонкой
        self.assertEqual(rows[0]["counter_check"], AFTER_EMERGENCY_CHECK)
        self.assertGreater(Decimal(rows[0]["volume"]), 0)
        self.assertEqual(rows[1]["counter_check"], EMERGENCY_CHECK)
        self.assertIn("after_emergency", [k for k, _ in self.events])

    def test_repeated_outage_reports_again(self):
        self.link.restore()
        self.st.poll_once()
        self.link.cut()
        self.st.poll_once()
        self.link.restore()
        self.st.poll_once()
        self.assertEqual([k for k, _ in self.events].count("link_back"), 2)

    def test_sticky_dose_limited_retries(self):
        self.link.restore()
        sent = []
        self.nz.line.driver.cancel = lambda a: sent.append(a)    # колонка «Сброс» принимает, но доза остаётся
        for _ in range(80):                                  # 20 с опроса по 0,25 с
            self.st.poll_once()
            self.clock.t += 0.25
        self.assertEqual(self.nz.status.state, State.AUTHORIZED)
        self.assertLessEqual(len(sent), 5)
        self.assertGreaterEqual(len(sent), 3)
        kinds = [k for k, _ in self.events]
        self.assertEqual(kinds.count("reset_sent"), 1)
        self.assertEqual(kinds.count("reset_stuck"), 1)
        stuck = next(d for k, d in self.events if k == "reset_stuck")
        self.assertEqual(stuck[1], "ТРК 1: доза не снимается — проверьте колонку")

    def run_flap(self, poll):
        self.link.restore()
        sent = []
        drv, addr = self.nz.line.driver, self.nz.addr
        drv.cancel = lambda a: sent.append(a)
        drv.poll = poll
        for _ in range(80):                                  # 20 с опроса по 0,25 с
            self.st.poll_once()
            self.clock.t += 0.25
        kinds = [k for k, _ in self.events]
        self.assertLessEqual(len(sent), 5)
        self.assertGreaterEqual(len(sent), 4)
        self.assertEqual(kinds.count("reset_sent"), 1)
        self.assertEqual(kinds.count("reset_stuck"), 1)
        return sent

    def test_flapping_authorized_idle(self):
        real, addr, n = self.link.real["poll"], self.nz.addr, [0]

        def poll(a):                                         # опросы через раз: «разрешено» / «свободна»
            if a != addr:
                return real(a)
            n[0] += 1
            return NozzleStatus(State.AUTHORIZED if n[0] % 2 else State.IDLE)
        self.run_flap(poll)

    def test_refresh_clears_then_returns(self):
        real, addr = self.link.real["poll"], self.nz.addr
        after_cmd = [False]

        def poll(a):                                         # сразу после «Сброса» — «свободна», потом снова доза
            if a != addr:
                return real(a)
            if after_cmd[0]:
                after_cmd[0] = False
                return NozzleStatus(State.IDLE)
            return NozzleStatus(State.AUTHORIZED)
        self.link.restore()
        drv = self.nz.line.driver
        sent = []

        def cancel(a):
            sent.append(a)
            after_cmd[0] = True
        drv.poll = poll
        drv.cancel = cancel
        stuck_after = None
        for _ in range(80):
            self.st.poll_once()
            if stuck_after is None and any(k == "reset_stuck" for k, _ in self.events):
                stuck_after = len(sent)
            self.clock.t += 0.25
        kinds = [k for k, _ in self.events]
        self.assertLessEqual(len(sent), 5)
        self.assertEqual(kinds.count("reset_sent"), 1)
        self.assertEqual(kinds.count("reset_stuck"), 1)
        self.assertGreaterEqual(stuck_after, 3)

    def test_two_nozzles_share_throttle(self):
        self.link.restore()
        other = self.st.find(1, 2)
        drv = self.nz.line.driver
        real = self.link.real["poll"]
        sent = []
        drv.cancel = lambda a: sent.append(a)
        drv.poll = lambda a: (NozzleStatus(State.AUTHORIZED) if a == self.nz.addr else
                              NozzleStatus(State.BMU_PRESET) if a == other.addr else real(a))
        for _ in range(20):                                  # 5 с: оба рукава с дозой — один «Сброс» за окно
            self.st.poll_once()
            self.clock.t += 0.25
        self.assertLessEqual(len(sent), 2)

    def test_entering_fueling_stopped_at_once(self):
        self.link.restore()
        drv, addr, real = self.nz.line.driver, self.nz.addr, self.link.real["poll"]
        state = [State.AUTHORIZED]
        cmds = []
        drv.poll = lambda a: NozzleStatus(state[0], nozzle_up=state[0] == State.FUELING) if a == addr else real(a)
        drv.cancel = lambda a: cmds.append(("cancel", self.clock.t))
        drv.stop = lambda a: cmds.append(("stop", self.clock.t))
        self.st.poll_once()                                  # t=0: «разрешено» — «Сброс»
        self.assertEqual(cmds, [("cancel", 0.0)])
        self.clock.t = 1.0
        state[0] = State.FUELING                             # клиент начал лить — останов сразу, не через 5 с
        self.st.poll_once()
        self.assertEqual(cmds[-1], ("stop", 1.0))
        while self.clock.t < 5.75:                           # всё ещё льёт: повтор не раньше t=6
            self.clock.t += 0.25
            self.st.poll_once()
        self.assertEqual(len(cmds), 2)
        self.clock.t = 6.0
        self.st.poll_once()
        self.assertEqual(cmds[-1], ("stop", 6.0))
        self.assertEqual(len(cmds), 3)

    def test_start_refused_while_dose_on_pump(self):
        self.link.restore()
        drv, addr, real = self.nz.line.driver, self.nz.addr, self.link.real["poll"]
        drv.cancel = lambda a: None                          # доза не снимается
        drv.poll = lambda a: NozzleStatus(State.AUTHORIZED) if a == addr else real(a)
        self.st.poll_once()
        with self.assertRaises(Rejected) as cm:
            self.st.unblock(1)
        self.assertIn("ТРК 1: доза ещё на колонке — дождитесь сброса или проверьте колонку", str(cm.exception))
        self.assertIn(1, self.st.needs_check)
        self.assertIn(1, self.st.blocked)

    def test_start_refused_with_pending_fill(self):
        self.link.restore()
        drv, addr, stopped = self.nz.line.driver, self.nz.addr, []
        real_poll = drv.poll

        def poll(a):                                         # клиент льёт по оставшейся дозе; после останова —
            if a != addr:                                    # «остановлена» с налитым (как Искра)
                return real_poll(a)
            if stopped:
                return NozzleStatus(State.STOPPED, volume=Decimal(3))
            return NozzleStatus(State.FUELING, nozzle_up=True, volume=Decimal(2))
        drv.poll = poll
        drv.stop = lambda a: stopped.append(a)
        drv.finish = lambda a: FillResult(Decimal(3), Decimal("184.50"), Decimal("61.50"))
        self.st.poll_once()                                  # налив без заказа -> останов
        self.st.poll_once()
        self.assertEqual(stopped, [addr])
        self.assertEqual(self.nz.status.state, State.STOPPED)
        texts = [d[1] for k, d in self.events if k == "reset_sent"]
        self.assertEqual(len(texts), 1)
        self.assertTrue(texts[0].endswith("закройте налив «Отменить заказ»"), texts[0])
        with self.assertRaises(Rejected) as cm:
            self.st.unblock(1)
        self.assertIn("сначала закройте налив кнопкой «Отменить заказ»", str(cm.exception))
        self.assertIn(1, self.st.needs_check)
        self.st.cancel(self.nz)                              # налитое — в журнал (для сверки)
        self.assertEqual(self.st.journal.recent()[0]["counter_check"], AFTER_EMERGENCY_CHECK)
        drv.poll = real_poll
        self.nz.line.emulator.nozzles[addr].state = "0"
        self.st.poll_once()
        self.st.unblock(1)
        self.assertNotIn(1, self.st.needs_check)

    def test_restart_first_message(self):
        texts = []
        st2 = Station(self.cfg, self.st.journal, clock=self.clock)    # та же база: отметка загружена
        st2.on_event = lambda k, d: texts.append(d[1]) if k == "link_back" else None
        for line in st2.lines:
            line.open()
        st2.poll_once()
        self.assertEqual(texts, ["ТРК 1 требует проверки — проверьте колонку и нажмите «Старт»"])

    def test_start_refused_while_offline(self):
        with self.assertRaises(Rejected):
            self.st.unblock(1)
        self.assertIn(1, self.st.needs_check)
        self.st.start_all()                                  # «Старт все» пост «требует проверки» не открывает
        self.assertIn(1, self.st.blocked)
        self.assertIn(1, self.st.needs_check)


class LinkBackScreen(Base):
    def test_message_and_start(self):
        nz = self.order(1, "1000")
        self.start(nz)
        link = Link(nz)
        link.cut()
        self.st.poll_once()
        self.st.emergency_close(nz, Decimal(0), Decimal(0))
        self.w.wait_idle()
        self.w.tick()
        link.restore()
        self.st.poll_once()
        app.processEvents()
        self.w.tick()
        texts = [m.text for m in self.w.board.active(self.w.clock())]
        self.assertIn("Связь с ТРК 1 восстановлена — проверьте колонку и нажмите «Старт»", texts)
        self.assertTrue(any("«Сброс»" in t for t in texts))
        self.w.select(1)
        self.assertEqual(self.w.panel.btn_stop.text(), "Старт")
        self.w.panel.btn_stop.click()
        self.w.wait_idle()
        self.w.tick()
        self.assertNotIn(1, self.st.needs_check)
        texts = [m.text for m in self.w.board.active(self.w.clock())]
        self.assertFalse(any("восстановлена" in t for t in texts))

    def test_after_emergency_message(self):
        nz = self.st.find(1, 1)
        self.w._on_event("after_emergency", (nz, {}))
        self.w.tick()
        texts = [m.text for m in self.w.board.active(self.w.clock())]
        self.assertIn("ТРК 1: колонка передала налив после аварийного сброса — сверьте с записью оператора", texts)
        self.w._on_event("reset_stuck", (nz, "ТРК 1: доза не снимается — проверьте колонку"))
        self.assertTrue(self.w.board.has("reset_stuck:1"))

    def test_refund_message_cleared_by_new_order(self):
        nz = self.order(1, "1000")
        self.start(nz)
        link = Link(nz)
        link.cut()
        self.st.poll_once()
        self.st.emergency_close(nz, Decimal(0), Decimal(0))
        app.processEvents()
        self.w.tick()
        self.assertTrue(self.w.board.has("emergency:1"))
        link.restore()
        self.st.poll_once()
        self.st.unblock(1)
        self.st.poll_once()
        app.processEvents()
        self.order(1, "300")
        app.processEvents()
        self.w.tick()
        self.assertFalse(self.w.board.has("emergency:1"))


if __name__ == "__main__":
    unittest.main()
