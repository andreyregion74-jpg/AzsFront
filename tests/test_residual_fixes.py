"""Остаточные ошибки рабочего места: гонка «Закрыть» с опросом, «Долив» после «Стоп все», Искра без суммарника,
сброс Искры во время налива."""

import contextlib
import io
import os
import sys
import threading
import time
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level, MessageBoard, check_station  # noqa: E402
from azsfront.protocols.common import PresetKind, ProtocolError, Rejected, State  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

_journals: list = []


def tearDownModule():
    while _journals:
        _journals.pop().close()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def make(mode="auto"):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": mode}
    j = Journal(":memory:")
    _journals.append(j)
    st = Station(cfg, j, clock=clock)
    events = []
    st.on_event = lambda kind, data: events.append((kind, data))
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock, events, cfg


def run(st, clock, seconds, step=0.5):
    t = 0.0
    while t < seconds:
        clock.advance(step)
        st.poll_once()
        t += step


def iskra_reset_during_fill(st, clock, liters_seconds=2):
    """Искра, предоплата 500 ₽ наличными: клиент снял кран прямо перед «Сбросом» из «Стоп все» — налито 3 л."""
    nz = st.find(3, 1)
    emu = nz.line.emulator
    st.preset(nz, PresetKind.MONEY, Decimal(500))
    st.poll_once()
    assert nz.status.state == State.AUTHORIZED
    orig = nz.line.driver.cancel

    def racy(addr):
        emu.lift(addr)
        clock.advance(liters_seconds)           # 1,5 л/с × 2 с = 3 л
        return orig(addr)
    nz.line.driver.cancel = racy
    return nz


def red(board: MessageBoard, now: float = 0.0) -> dict:
    return {m.key: m.text for m in board.active(now) if m.level == Level.RED}


class CloseRaceKeepsPolling(unittest.TestCase):
    """1. «Закрыть» и автозакрытие опросом одновременно: проигравший не шлёт итоги на свободную колонку, опрос жив."""

    def test_worker_finish_vs_poll_finish(self):
        st, clock, events, _ = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(3))
        nz.line.emulator.lift(nz.addr)
        clock.advance(10)                       # доза отпущена, опрос ещё не видел
        drv = nz.line.driver
        o_poll, o_finish = drv.poll, drv.finish
        seen_finished, polls, finishes = threading.Event(), [], []

        def poll(addr):
            s = o_poll(addr)
            if addr == nz.addr:
                polls.append(s.state)
                if s.state == State.FINISHED:
                    seen_finished.set()
            return s

        def finish(addr):
            finishes.append(addr)
            return o_finish(addr)
        drv.poll, drv.finish = poll, finish
        st.poll_interval = 0.01
        lock = st._lock(nz.pump)
        lock.acquire()                          # рабочий поток «Закрыть» держит пост
        t = threading.Thread(target=st._run, daemon=True)
        t.start()
        try:
            self.assertTrue(seen_finished.wait(5))
            time.sleep(0.1)                     # поток опроса уже ждёт замок в finish
            row = st.finish(nz)                 # «Закрыть» выигрывает
            self.assertIsNotNone(row)
        finally:
            lock.release()
        time.sleep(0.2)
        n = len(polls)
        time.sleep(0.2)
        try:
            self.assertTrue(t.is_alive(), "поток опроса умер")
            self.assertGreater(len(polls), n, "опрос остановился")
            self.assertEqual(finishes, [nz.addr], "итоги запрошены повторно на свободной колонке")
            self.assertEqual(len(st.journal.recent()), 1)
        finally:
            st._stop.set()
            t.join(2)

    def test_run_survives_unexpected_error(self):
        st, clock, events, _ = make("auto")
        calls = []
        orig = st.poll_once

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("сбой")
            orig()
        st.poll_once = flaky
        st.poll_interval = 0.01
        t = threading.Thread(target=st._run, daemon=True)
        with contextlib.redirect_stderr(io.StringIO()) as err:      # трассировка сбоя — не в вывод тестов
            t.start()
            time.sleep(0.2)
            st._stop.set()
            t.join(2)
        self.assertIn("сбой", err.getvalue())
        self.assertGreater(len(calls), 2)
        self.assertTrue(any(k == "error" for k, _ in events))

    def test_auto_rejection_does_not_break_poll_once(self):
        st, clock, events, _ = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(3))
        nz.line.emulator.lift(nz.addr)
        clock.advance(10)

        def refuse(addr):
            raise Rejected("CAN", "CAN")
        nz.line.driver.finish = refuse
        st.poll_once()                          # без исключения
        self.assertTrue(any(k == "error" for k, _ in events))

    def test_close_button_not_for_finished_without_awaiting(self):
        st, clock, events, cfg = make("auto")
        w = Workstation(st, cfg, st.journal)
        self.addCleanup(close_ws, w)
        nz = st.find(1, 1)
        from azsfront.protocols.common import NozzleStatus
        nz.status = NozzleStatus(State.FINISHED, volume=Decimal(3))     # закроет опрос, не оператор
        w.select(1)
        self.assertFalse(w.panel.btn_cancel_order.isEnabled())       # заказа нет — закрывать нечего

    def test_cancel_without_order_sends_no_command(self):
        st, clock, events, cfg = make("auto")
        nz = st.find(1, 1)
        from azsfront.protocols.common import NozzleStatus
        nz.status = NozzleStatus(State.FINISHED, volume=Decimal(3))     # опрос уже закрыл продажу
        sent = []
        for name in ("cancel", "stop", "finish", "preset"):
            setattr(nz.line.driver, name, lambda *a, n=name: sent.append(n))
        st.cancel(nz)
        self.assertEqual(sent, [])
        self.assertIsNone(nz.order)


class ResumeAfterStopAll(unittest.TestCase):
    """2. «Долив» не обходит «Стоп все» / блокировку."""

    def underfill(self):
        st, clock, events, cfg = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 2)
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 1)
        self.assertTrue(nz.awaiting)
        return st, clock, nz, cfg

    def test_resume_refused_when_blocked(self):
        st, clock, nz, _ = self.underfill()
        st.stop_all()
        with self.assertRaises(Rejected):
            st.resume(nz)
        st.poll_once()
        self.assertNotIn(nz.status.state, (State.AUTHORIZED, State.FUELING))
        self.assertTrue(nz.awaiting)

    def test_resume_button_disabled_when_blocked(self):
        st, clock, nz, cfg = self.underfill()
        w = Workstation(st, cfg, st.journal)
        self.addCleanup(close_ws, w)
        w.select(1)
        self.assertTrue(w.panel.btn_resume.isEnabled())
        st.block(1)
        w.select(1)
        self.assertFalse(w.panel.btn_resume.isEnabled())


class IskraWithoutCounter(unittest.TestCase):
    """3. Искра без достоверного суммарника: ноль после «Сброса» не доказывает, что ничего не налито."""

    def test_order_not_held_without_counter(self):
        st, clock, events, _ = make("auto")
        nz = st.find(3, 1)

        def no_totals(addr):
            raise ProtocolError("суммарник не читается")
        nz.line.driver.totals = no_totals
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertIsNone(nz.order.counter_start)
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        with self.assertRaises(ProtocolError):
            st.stop_all()
        self.assertIsNotNone(nz.order)
        self.assertFalse(nz.order.held)
        st.start_all()
        with self.assertRaises(Rejected):
            st.allow(nz)                        # второй полной дозы «Пуском» нет
        board = MessageBoard()
        check_station(board, st, datetime.now(), 0.0, 30)
        self.assertIn("reset:3", red(board))


class IskraResetDuringFill(unittest.TestCase):
    """4. Искра: «Сброс» во время налива — продажа закрывается с литрами по суммарнику, сообщение не теряется."""

    def test_close_writes_journal_from_counter(self):
        st, clock, events, _ = make("auto")
        nz = iskra_reset_during_fill(st, clock)
        try:
            st.stop_all()
        except ProtocolError:
            pass
        self.assertIsNotNone(nz.order)
        self.assertFalse(nz.order.held)
        st.start_all()
        run(st, clock, 1)
        self.assertIsNotNone(nz.order)          # сама не закрылась и не потерялась
        st.finish(nz)                           # «Закрыть»
        self.assertIsNone(nz.order)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(Decimal(r["volume"]), Decimal(3))
        self.assertEqual(r["payment"], "наличные")
        self.assertEqual(Decimal(r["prepaid"]), Decimal(500))
        self.assertEqual(Decimal(r["amount"]), Decimal("208.50"))
        self.assertEqual(Decimal(r["refund"]), Decimal("291.50"))

    def test_counter_liters_not_above_money_dose(self):
        # «обезьяна» multi seed 1: суммарник Искры — 2 знака с усечением, 126160.40 − 126157.15 = 3.25 л при дозе
        # 200 ₽ / 61.57 = 3.248 л -> сумма 200.10 ₽ больше предоплаты. Колонка не наливает больше дозы
        st, clock, events, _ = make("auto")
        nz = st.find(3, 1)
        emu = nz.line.emulator.nozzles[nz.addr]
        emu.total_l = Decimal("1000.009")               # суммарник 1000.00; после дозы 2.877 л -> 1002.88
        st.preset(nz, PresetKind.MONEY, Decimal(200))
        st.poll_once()
        dose = (Decimal(200) / nz.order.price).quantize(Decimal("0.001"), rounding="ROUND_DOWN")
        orig = nz.line.driver.cancel

        def racy(addr):
            nz.line.emulator.lift(addr)
            clock.advance(5)                            # колонка успела налить всю дозу
            return orig(addr)
        nz.line.driver.cancel = racy
        try:
            st.stop_all()
        except ProtocolError:
            pass
        self.assertEqual(emu.total_l - Decimal("1000.009"), dose)
        st.cancel(nz)
        r = st.journal.recent()[0]
        self.assertLessEqual(Decimal(r["volume"]), dose)
        self.assertLessEqual(Decimal(r["amount"]), Decimal(200))
        self.assertGreaterEqual(Decimal(r["refund"]), 0)

    def test_cancel_also_journals(self):
        st, clock, events, _ = make("auto")
        nz = iskra_reset_during_fill(st, clock)
        try:
            st.stop_all()
        except ProtocolError:
            pass
        st.cancel(nz)                           # «Отмена» не стирает продажу
        self.assertIsNone(nz.order)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal(3))

    def test_message_survives_start_all_until_closed(self):
        st, clock, events, cfg = make("auto")
        w = Workstation(st, cfg, st.journal)
        self.addCleanup(close_ws, w)
        nz = iskra_reset_during_fill(st, clock)
        w.stop_all()
        w.wait_idle()
        w.tick(0.0)
        msgs = red(w.board)
        self.assertIn("reset:3", msgs)
        self.assertIn("3", msgs["reset:3"])
        w.do_operation("start_all")
        w.wait_idle()
        w.tick(0.0)
        self.assertIn("reset:3", red(w.board))  # успешный «Старт все» не снимает
        self.assertTrue(w.panel.cancel_order_nozzle(3) is nz)
        w.select(3)
        self.assertTrue(w.panel.btn_cancel_order.isEnabled())
        w.do_operation("cancel_order")
        w.wait_idle()
        w.tick(0.0)
        self.assertIsNone(nz.order)
        self.assertNotIn("reset:3", red(w.board))
        self.assertEqual(Decimal(st.journal.recent()[0]["volume"]), Decimal(3))


class HugeDoseRejected(unittest.TestCase):
    """«Обезьяна» demo seed 1: заказ 9 999 999 ₽ — на «Пуск» драйвер падал ValueError (6 цифр дозы), а не отказом."""

    def check(self, pump, nozzle, mode, kind, value):
        st, clock, events, _ = make(mode)
        nz = st.find(pump, nozzle)
        if mode == "auto":
            with self.assertRaises(Rejected) as cm:
                st.preset(nz, kind, value)
            self.assertIsNone(nz.order)
        else:
            st.preset(nz, kind, value)
            with self.assertRaises(Rejected) as cm:
                st.allow(nz)                             # «Пуск»
            self.assertTrue(nz.order.held)               # заказ не ушёл; снимается «Отменить заказ»
            st.cancel(nz)
            self.assertIsNone(nz.order)
        self.assertIn("не помещается", str(cm.exception))
        run(st, clock, 1)                               # опрос жив
        self.assertNotEqual(nz.status.state, State.OFFLINE)

    def test_topaz_money_and_volume(self):
        for mode in ("auto", "confirm"):
            self.check(1, 2, mode, PresetKind.MONEY, Decimal("9999999"))
            self.check(1, 2, mode, PresetKind.VOLUME, Decimal("9999999"))

    def test_iskra_money_and_volume(self):
        for mode in ("auto", "confirm"):
            self.check(3, 1, mode, PresetKind.MONEY, Decimal("9999999"))
            self.check(3, 1, mode, PresetKind.VOLUME, Decimal("9999999"))


if __name__ == "__main__":
    unittest.main()
