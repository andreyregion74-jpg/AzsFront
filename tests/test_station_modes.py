"""Режим пуска «с подтверждением», блокировка и отключение ТРК."""

import sys
import time
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import FillResult, NozzleStatus, PresetKind, ProtocolError, Rejected, State  # noqa: E402

_journals: list = []                    # закрываются после модуля — без ResourceWarning в выводе


def _journal(path: str = ":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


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


def make(mode="confirm"):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": mode}
    st = Station(cfg, _journal(), clock=clock)
    events = []
    st.on_event = lambda kind, data: events.append((kind, data))
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock, events


def run(st, clock, seconds, step=0.5):
    t = 0.0
    while t < seconds:
        clock.advance(step)
        st.poll_once()
        t += step


def cut_link(nz):
    def dead(addr):
        raise ProtocolError("нет ответа")
    nz.line.driver.poll = dead


class Modes(unittest.TestCase):
    def test_confirm_mode_sends_nothing_until_allow(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        self.assertEqual(st.start_mode, "confirm")
        sent = []
        orig = nz.line.driver.preset
        nz.line.driver.preset = lambda *a, **k: (sent.append(a), orig(*a, **k))[1]
        order = st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        self.assertEqual(nz.status.state, State.IDLE)
        self.assertTrue(nz.order.held)
        self.assertIsNone(order.counter_start)
        self.assertEqual(sent, [])
        self.assertIn("order", [k for k, _ in events])
        st.allow(nz)
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        self.assertFalse(nz.order.held)
        self.assertEqual(len(sent), 1)
        self.assertIsNotNone(nz.order.counter_start)

    def test_auto_mode_unchanged(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        self.assertFalse(nz.order.held)

    def test_allow_offline_keeps_order(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        nz.line.driver.poll = lambda a: (_ for _ in ()).throw(ProtocolError("нет ответа"))
        st.poll_once()
        self.assertEqual(nz.status.state, State.OFFLINE)
        with self.assertRaises(Rejected) as cm:
            st.allow(nz)
        self.assertIn("нет связи", str(cm.exception))
        self.assertIsNotNone(nz.order)
        self.assertTrue(nz.order.held)
        st.cancel(nz)
        self.assertIsNone(nz.order)

    def test_allow_requires_held_order(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        with self.assertRaises(Rejected):
            st.allow(nz)

    def test_cancel_held_does_not_touch_driver(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        nz.line.driver.cancel = lambda a: self.fail("драйвер не должен вызываться")
        st.cancel(nz)
        self.assertIsNone(nz.order)

    def test_second_order_rejected(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        with self.assertRaises(Rejected):
            st.preset(nz, PresetKind.MONEY, Decimal(700))
        self.assertEqual(nz.order.value, 500)

    def test_block_refuses_preset(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.block(1)
        with self.assertRaises(Rejected) as cm:
            st.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertIn("заблокирована", str(cm.exception))
        self.assertIn(("post", 1), events)
        st.unblock(1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertIsNotNone(nz.order)

    def test_block_refuses_allow(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.block(1)
        with self.assertRaises(Rejected) as cm:
            st.allow(nz)
        self.assertIn("ТРК 1 заблокирована", str(cm.exception))
        self.assertTrue(nz.order.held)

    def test_disabled_refuses_preset(self):
        st, clock, events = make("confirm")
        st.disable(1)
        with self.assertRaises(Rejected):
            st.preset(st.find(1, 1), PresetKind.MONEY, Decimal(500))
        st.enable(1)
        st.preset(st.find(1, 1), PresetKind.MONEY, Decimal(500))

    def test_stop_all_blocks_everything(self):
        st, clock, events = make("auto")
        nz = st.find(3, 1)          # Искра: после останова кран снят -> STOPPED (у АЗТ 2.0 — «налив окончен»)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        self.assertEqual(nz.status.state, State.FUELING)
        st.stop_all()
        self.assertEqual(st.blocked, set(st.pumps()))
        run(st, clock, 2)
        self.assertEqual(nz.status.state, State.STOPPED)
        st.start_all()
        self.assertEqual(st.blocked, set())

    def test_stop_post_fueling_blocks_only_that_post_and_stops_fuel(self):
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        self.assertEqual(nz.status.state, State.FUELING)
        st.stop_post(3)
        self.assertEqual(st.blocked, {3})
        run(st, clock, 2)
        self.assertEqual(nz.status.state, State.STOPPED)
        self.assertIsNotNone(nz.order)                  # налитое ждёт закрытия
        st.cancel(nz)                                   # «Отменить заказ» закрывает налитое через finish
        self.assertIsNone(nz.order)
        self.assertTrue([d for k, d in events if k == "fill"])

    def test_stop_post_holds_authorized_order(self):
        for pump in (1, 3):
            st, clock, events = make("auto")
            nz = st.find(pump, 1)
            st.preset(nz, PresetKind.MONEY, Decimal(500))
            st.poll_once()
            self.assertEqual(nz.status.state, State.AUTHORIZED)
            st.stop_post(pump)
            self.assertEqual(st.blocked, {pump})
            self.assertTrue(nz.order.held, f"ТРК {pump}")
            nz.line.emulator.lift(nz.addr)
            run(st, clock, 3)
            self.assertNotEqual(nz.status.state, State.FUELING)
            self.assertEqual(nz.status.volume, 0)

    def test_stop_post_second_call_only_blocks(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.stop_post(1)
        calls = []
        nz.line.driver.stop = lambda *a: calls.append("stop")
        nz.line.driver.cancel = lambda *a: calls.append("cancel")
        st.stop_post(1)
        self.assertEqual(calls, [])
        self.assertEqual(st.blocked, {1})

    def test_stop_post_retries_on_blocked_but_fueling_post(self):
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        calls = []
        real = nz.line.driver.stop

        def boom(*a):
            calls.append(1)
            raise ProtocolError("нет ответа")
        nz.line.driver.stop = boom
        with self.assertRaises(ProtocolError):
            st.stop_post(3)
        with self.assertRaises(ProtocolError):
            st.stop_post(3)                             # заблокирован, но льёт — останов повторяется
        self.assertEqual(len(calls), 2)
        nz.line.driver.stop = real
        st.stop_post(3)
        run(st, clock, 2)
        self.assertNotEqual(nz.status.state, State.FUELING)

    def test_stop_post_error_names_pump(self):
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)

        def boom(*a):
            raise ProtocolError("нет ответа")
        nz.line.driver.stop = boom
        with self.assertRaises(ProtocolError) as cm:
            st.stop_post(3)
        self.assertIn("ТРК 3", str(cm.exception))
        self.assertEqual(st.blocked, {3})

    def test_stop_all_holds_authorized_order(self):
        for pump in (1, 3):
            st, clock, events = make("auto")
            nz = st.find(pump, 1)
            st.preset(nz, PresetKind.MONEY, Decimal(500))
            st.poll_once()
            self.assertEqual(nz.status.state, State.AUTHORIZED)
            st.stop_all()
            nz.line.emulator.lift(nz.addr)
            run(st, clock, 3)
            self.assertNotEqual(nz.status.state, State.FUELING, f"ТРК {pump}")
            self.assertEqual(nz.status.volume, 0)
            self.assertIsNotNone(nz.order)
            self.assertTrue(nz.order.held)
            self.assertIsNone(nz.order.counter_start)
            self.assertEqual(nz.order.value, 500)
            self.assertEqual([d for k, d in events if k == "fill"], [])
            st.start_all()
            nz.line.emulator.hang(nz.addr)
            run(st, clock, 2)
            st.allow(nz)
            st.poll_once()
            self.assertEqual(nz.status.state, State.AUTHORIZED, f"ТРК {pump}")

    def test_stop_all_topaz_fueling(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        self.assertEqual(nz.status.state, State.FUELING)
        st.stop_all()
        run(st, clock, 2)
        self.assertEqual(nz.status.state, State.FINISHED)
        self.assertGreater(nz.status.volume, 0)
        self.assertEqual(st.blocked, set(st.pumps()))

    def test_stop_all_reports_failed_stops_after_blocking(self):
        st, clock, events = make("auto")
        a, b = st.find(1, 1), st.find(3, 1)
        for nz in (a, b):
            st.preset(nz, PresetKind.VOLUME, Decimal(30))
            nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)

        def bad(addr):
            raise ProtocolError("нет ответа")
        a.line.driver.stop = bad
        with self.assertRaises(ProtocolError) as cm:
            st.stop_all()
        self.assertIn("ТРК 1", str(cm.exception))
        self.assertNotIn("ТРК 3", str(cm.exception))
        self.assertEqual(st.blocked, set(st.pumps()))
        run(st, clock, 2)
        self.assertEqual(b.status.state, State.STOPPED)       # остальные всё равно остановлены

    def test_held_order_not_consumed_by_foreign_fill(self):
        st, clock, events = make("confirm")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        emu = nz.line.emulator
        emu.bmu_preset(nz.addr, Decimal("5"))
        st.poll_once()
        self.assertEqual(nz.status.state, State.BMU_PRESET)
        # доза с кнопок самой колонки не должна забрать удержанный заказ
        with self.assertRaises(Rejected) as cm:
            st.authorize_bmu(nz)
        self.assertIn("ожида", str(cm.exception))
        run(st, clock, 3)
        self.assertTrue(nz.order.held)
        self.assertEqual(nz.order.payment, "наличные")

    def test_auto_ignores_held_order_on_finished(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500), payment="банковская карта")
        nz.line.driver.finish = lambda a: FillResult(Decimal(3), Decimal(150), Decimal(50))   # налив «с кнопок» колонки
        nz.status = NozzleStatus(State.FINISHED)        # как в poll_once: статус обновлён до _auto
        st._auto(nz, NozzleStatus(State.FUELING), nz.status)
        self.assertIsNotNone(nz.order)
        self.assertTrue(nz.order.held)
        row = st.journal.recent()[0]
        self.assertEqual((row["prepaid"], row["payment"]), ("", ""))     # данные удержанного заказа не подмешаны

    def test_disabled_on_dead_line_not_offline(self):
        st, clock, events = make("confirm")
        st.disable(3)
        line = st.find(3, 1).line
        line.close()
        line.open = lambda: setattr(line, "error", "порт занят")
        for nz in line.nozzles:
            nz.status = NozzleStatus(State.IDLE)
        st.poll_once()
        self.assertEqual(st.find(3, 1).status.state, State.IDLE)

    def test_allow_sends_quoted_price(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        quoted = nz.price
        st.preset(nz, PresetKind.VOLUME, Decimal(5))
        nz.price = Decimal("99.00")
        sent = []
        orig = nz.line.driver.preset
        nz.line.driver.preset = lambda a, k, v, p: (sent.append(p), orig(a, k, v, p))[1]
        st.allow(nz)
        self.assertEqual(sent, [quoted])

    def test_disabled_not_polled(self):
        st, clock, events = make("confirm")
        st.disable(3)
        calls = []
        for nz in st.nozzles:
            if nz.pump == 3:
                orig = nz.line.driver.poll
                nz.line.driver.poll = lambda a, o=orig: (calls.append(a), o(a))[1]
        st.poll_once()
        self.assertEqual(calls, [])
        self.assertNotEqual(st.find(3, 1).status.state, State.OFFLINE)
        st.enable(3)
        st.poll_once()
        self.assertTrue(calls)

    def test_pumps_sorted(self):
        st, clock, events = make()
        self.assertEqual(st.pumps(), [1, 2, 3])


class FinalReviewFixes(unittest.TestCase):
    """Правки финального ревью: гонка «Стоп все», порядок остановов, «Откл.», режим пуска, один заказ на пост."""

    def test_hold_race_topaz_flow_before_reset_closes_sale(self):
        """Налив начался между опросом и «Сбросом»: заказ не удерживается, продажа закрывается с заказом."""
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        emu = nz.line.emulator
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        orig = nz.line.driver.cancel

        def racy(addr):
            emu.lift(addr)              # клиент снял кран — пошёл налив
            clock.advance(2)
            return orig(addr)           # «Сброс» превращается в останов
        nz.line.driver.cancel = racy
        st.stop_all()
        self.assertIsNotNone(nz.order)
        self.assertFalse(nz.order.held)
        run(st, clock, 1)
        if nz.order is not None:        # недолив за наличные ждёт «Закрыть»
            self.assertTrue(nz.awaiting)
            st.finish(nz)
        self.assertIsNone(nz.order)
        fills = [d[1] for k, d in events if k == "fill"]
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["payment"], "наличные")
        self.assertEqual(Decimal(fills[0]["prepaid"]), Decimal(500))
        self.assertGreater(Decimal(fills[0]["volume"]), 0)
        st.start_all()
        with self.assertRaises(Rejected):
            st.allow(nz)                # повторно полную дозу не налить

    def test_hold_race_iskra_counter_moved_not_held(self):
        """Искра: после «Сброса» объём 0, но суммарник сдвинулся — заказ не удерживается, ошибка с ТРК."""
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        emu = nz.line.emulator
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        orig = nz.line.driver.cancel

        def racy(addr):
            emu.lift(addr)
            clock.advance(2)
            return orig(addr)
        nz.line.driver.cancel = racy
        with self.assertRaises(ProtocolError) as cm:
            st.stop_all()
        self.assertIn("ТРК 3", str(cm.exception))
        self.assertIsNotNone(nz.order)
        self.assertFalse(nz.order.held)
        st.start_all()
        with self.assertRaises(Rejected):
            st.allow(nz)

    def test_stop_all_stops_cached_fueling_before_any_poll(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 2)
        self.assertEqual(nz.status.state, State.FUELING)
        calls = []
        drv = nz.line.driver
        o_poll, o_stop = drv.poll, drv.stop
        drv.poll = lambda a: (calls.append(("poll", a)), o_poll(a))[1]
        drv.stop = lambda a: (calls.append(("stop", a)), o_stop(a))[1]
        st.stop_all()
        self.assertEqual(calls[0], ("stop", nz.addr))

    def test_stop_all_skips_refresh_of_offline(self):
        st, clock, events = make("auto")
        nz = st.find(3, 2)
        nz.status = NozzleStatus(State.OFFLINE, error="нет ответа")
        polled = []
        drv = nz.line.driver
        orig = drv.poll
        drv.poll = lambda a: (polled.append(a), orig(a))[1]
        st.stop_all()
        self.assertNotIn(nz.addr, polled)

    def test_stop_all_cached_fueling_already_finished_is_not_failure(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(3))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 1)
        self.assertEqual(nz.status.state, State.FUELING)
        clock.advance(10)               # доза уже отпущена, кэш ещё «налив»
        st.stop_all()                   # без ошибки «не удалось остановить»

    def test_stop_all_waits_for_allow_on_same_nozzle(self):
        """«Пуск» и «Стоп все» одновременно: доза, ушедшая в линию, снимается и заказ удерживается."""
        import threading
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        drv = nz.line.driver
        orig = drv.preset
        inside, go = threading.Event(), threading.Event()

        def slow(*a):
            inside.set()
            go.wait(5)
            return orig(*a)
        drv.preset = slow
        t1 = threading.Thread(target=st.allow, args=(nz,))
        t1.start()
        self.assertTrue(inside.wait(5))
        t2 = threading.Thread(target=st.stop_all)
        t2.start()
        time.sleep(0.1)
        go.set()
        t1.join(5)
        t2.join(5)
        st.poll_once()
        self.assertNotIn(nz.status.state, (State.AUTHORIZED, State.FUELING))
        self.assertIsNotNone(nz.order)
        self.assertTrue(nz.order.held)

    def test_disable_refuses_busy_post(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        with self.assertRaises(Rejected):
            st.disable(1)               # удержанный заказ
        self.assertNotIn(1, st.disabled)
        st.allow(nz)
        st.poll_once()
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 1)
        self.assertEqual(nz.status.state, State.FUELING)
        with self.assertRaises(Rejected):
            st.disable(1)               # идёт налив
        self.assertNotIn(1, st.disabled)
        free = st.find(2, 1)
        free.line.emulator.lift(free.addr)
        st.poll_once()
        with self.assertRaises(Rejected):
            st.disable(2)               # кран снят
        free.line.emulator.hang(free.addr)
        st.poll_once()
        st.disable(2)
        self.assertIn(2, st.disabled)
        nz3 = st.find(3, 1)
        for n in st.nozzles:
            if n.pump == 3:
                n.status = NozzleStatus(State.OFFLINE)
        st.disable(3)                   # нет связи — отключить можно
        self.assertIn(3, st.disabled)
        self.assertIsNone(nz3.order)

    def test_start_mode_fail_closed(self):
        for mode in ("Confirm", "garbage", "", None, "AUTO"):
            st, clock, events = make(mode)
            self.assertEqual(st.start_mode, "confirm", repr(mode))
            nz = st.find(1, 1)
            st.preset(nz, PresetKind.MONEY, Decimal(500))
            self.assertTrue(nz.order.held, repr(mode))
        st, clock, events = make("confirm")
        st.start_mode = "garbage"       # подмена атрибута тоже не открывает налив
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertTrue(nz.order.held)

    def test_one_order_per_post(self):
        for mode in ("confirm", "auto"):
            st, clock, events = make(mode)
            st.preset(st.find(1, 1), PresetKind.MONEY, Decimal(500))
            with self.assertRaises(Rejected) as cm:
                st.preset(st.find(1, 2), PresetKind.MONEY, Decimal(300))
            self.assertIn("ТРК 1", str(cm.exception))
            self.assertIsNone(st.find(1, 2).order)
            st.preset(st.find(2, 1), PresetKind.MONEY, Decimal(300))     # другой пост — можно

    def test_accepted_stored_on_order_and_journal(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        order = st.preset(nz, PresetKind.MONEY, Decimal(1000), accepted=Decimal("5000"))
        self.assertEqual(order.accepted, Decimal("5000"))
        self.assertEqual(nz.order.accepted, Decimal("5000"))
        row = st.journal.add(nz, order, FillResult(Decimal("13.35"), Decimal("1000"), nz.price))
        self.assertEqual(row["accepted"], "5000")
        self.assertEqual(st.journal.recent(1)[0]["accepted"], "5000")
        row = st.journal.add(nz, None, FillResult(Decimal("1"), Decimal("1"), nz.price))
        self.assertEqual(row["accepted"], "")

    def test_accepted_kept_in_auto_mode_and_journaled(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        order = st.preset(nz, PresetKind.MONEY, Decimal(1000), accepted=Decimal("5000"))
        self.assertFalse(order.held)
        self.assertEqual(nz.order.accepted, Decimal("5000"))
        row = st.journal.add(nz, nz.order, FillResult(Decimal("16.26"), Decimal("1000"), nz.price))
        self.assertEqual(row["accepted"], "5000")
        self.assertEqual(st.journal.recent(1)[0]["accepted"], "5000")

    def test_journal_migrates_accepted_column(self):
        import sqlite3, tempfile, os
        d = tempfile.mkdtemp()
        path = os.path.join(d, "j.db")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE fills (id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT)")
        db.commit()
        db.close()
        j = _journal(path)
        cols = {r[1] for r in j.db.execute("PRAGMA table_info(fills)")}
        self.assertIn("accepted", cols)


if __name__ == "__main__":
    unittest.main()
