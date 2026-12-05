"""Сценарии продаж на уровне Station: запрет отпуска при закрытой смене (дальше — постоплата, перенос заказа)."""

import sys
import threading
import time
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import SHIFT_CLOSED_TEXT, Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind, ProtocolError, Rejected, State  # noqa: E402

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


def make(mode="confirm", tweak=None):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": mode}
    if tweak is not None:
        tweak(cfg)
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


class ShiftGate(unittest.TestCase):
    def test_closed_shift_refuses_preset_allow_resume_bmu(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        held = st.preset(nz, PresetKind.MONEY, Decimal(500))        # до закрытия смены: удержан
        nz2 = st.find(2, 1)
        calls = []
        for name in ("preset", "authorize", "resume"):
            orig = getattr(nz.line.driver, name)
            setattr(nz.line.driver, name, lambda *a, _o=orig, _n=name, **k: (calls.append(_n), _o(*a, **k))[1])
        st.start_mode = "auto"                                      # недолив создаём на другом посту
        under = st.preset(nz2, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        nz2.line.emulator.lift(nz2.addr)
        run(st, clock, 2)
        nz2.line.emulator.hang(nz2.addr)
        run(st, clock, 1)
        self.assertTrue(nz2.awaiting)
        self.assertIsNotNone(under)
        calls.clear()
        st.sales_open = lambda: False
        nz3 = st.find(3, 1)
        for fn in (lambda: st.preset(nz3, PresetKind.MONEY, Decimal(100)),
                   lambda: st.allow(nz),
                   lambda: st.resume(nz2),
                   lambda: st.authorize_bmu(nz3)):
            with self.assertRaises(Rejected) as cm:
                fn()
            self.assertEqual(str(cm.exception), SHIFT_CLOSED_TEXT)
        self.assertTrue(held.held)
        self.assertEqual(calls, [])

    def test_closed_shift_allows_stop_cancel(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 2)
        self.assertEqual(nz.status.state, State.FUELING)
        st.sales_open = lambda: False
        run(st, clock, 1)
        self.assertEqual(nz.status.state, State.FUELING)            # налив идёт опросом
        st.stop_all()
        run(st, clock, 1)
        self.assertNotEqual(nz.status.state, State.FUELING)
        st.cancel(nz)
        self.assertIsNone(nz.order)
        self.assertEqual(len(st.journal.recent()), 1)

    def test_closed_shift_allows_emergency(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        cut_link(nz)
        st.poll_once()
        self.assertEqual(nz.status.state, State.OFFLINE)
        st.sales_open = lambda: False
        st.emergency_close(nz, Decimal("1.00"), Decimal("61.00"))
        self.assertEqual(len(st.journal.recent()), 1)


def fill_and_hang(st, clock, nz, seconds):
    st.poll_once()
    nz.line.emulator.lift(nz.addr)
    run(st, clock, seconds)
    nz.line.emulator.hang(nz.addr)
    run(st, clock, 1)


class Postpay(unittest.TestCase):
    def test_postpay_held_until_allow(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        calls = []
        orig = nz.line.driver.preset
        nz.line.driver.preset = lambda *a, **k: (calls.append(a), orig(*a, **k))[1]
        order = st.preset(nz, PresetKind.MONEY, Decimal(500), postpay=True)
        self.assertTrue(order.held)
        self.assertTrue(order.postpay)
        self.assertIsNone(order.prepaid)
        self.assertIsNone(order.accepted)
        self.assertEqual(calls, [])

    def test_postpay_fill_writes_unpaid(self):
        st, clock, events = make("auto")
        st.payments["наличные"]["close_confirm"] = "always"     # обычный заказ ждал бы оператора
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(5), postpay=True)
        fill_and_hang(st, clock, nz, 30)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["paid"], "0")
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal(5))
        self.assertFalse(nz.awaiting)
        self.assertIsNone(nz.order)
        kinds = [k for k, _ in events]
        self.assertNotIn("underfill", kinds)
        self.assertNotIn("await_close", kinds)

    def test_postpay_underfill_closes_without_wait(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(10), postpay=True)
        st.poll_once()
        nz.line.emulator.lift(nz.addr)
        while nz.status.volume < Decimal(4):
            clock.advance(0.5)
            st.poll_once()
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 1)
        self.assertIsNone(nz.order)
        self.assertFalse(nz.awaiting)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["paid"], "0")
        self.assertLess(Decimal(rows[0]["volume"]), Decimal(10))
        kinds = [k for k, _ in events]
        self.assertNotIn("underfill", kinds)
        self.assertNotIn("await_close", kinds)

    def test_unpaid_blocks_new_order(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(5), postpay=True)
        fill_and_hang(st, clock, nz, 30)
        row = st.journal.unpaid(nz.pump)
        self.assertIsNotNone(row)
        with self.assertRaises(Rejected) as cm:
            st.preset(nz, PresetKind.MONEY, Decimal(100))
        self.assertIn("не оплачена постоплата", str(cm.exception))
        self.assertIsNone(nz.order)
        other = st.find(2, 1)
        st.preset(other, PresetKind.MONEY, Decimal(100))            # другая ТРК — проходит
        self.assertIsNotNone(other.order)
        st.journal.settle(row["id"], "наличные", None)
        st.preset(nz, PresetKind.MONEY, Decimal(100))
        self.assertIsNotNone(nz.order)

    def test_unpaid_message_text(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        st.journal.unpaid = lambda pump: {"id": 1, "amount": "1234.5"} if pump == nz.pump else None
        with self.assertRaises(Rejected) as cm:
            st.preset(nz, PresetKind.MONEY, Decimal(100))
        self.assertEqual(str(cm.exception), f"ТРК {nz.pump}: не оплачена постоплата 1 234,50 ₽ — «Расчёт»")

    def _emergency(self, volume, amount):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(10), postpay=True)
        st.poll_once()
        cut_link(nz)
        st.poll_once()
        self.assertEqual(nz.status.state, State.OFFLINE)
        row = st.emergency_close(nz, volume, amount)
        return st, nz, row

    def test_postpay_emergency_unpaid(self):
        st, nz, row = self._emergency(Decimal(3), Decimal("184.50"))
        self.assertEqual(row["paid"], "0")
        self.assertIsNone(row["cash_return"])
        self.assertIsNotNone(st.journal.unpaid(nz.pump))

    def test_postpay_emergency_zero_amount(self):
        st, nz, row = self._emergency(Decimal(0), Decimal(0))
        self.assertEqual(row["paid"], "")
        self.assertIsNone(row["cash_return"])
        self.assertIsNone(st.journal.unpaid(nz.pump))


def spy_presets(st):
    """Все команды «задать дозу» драйверам всех линий — в список (линия, аргументы)."""
    calls = []
    for line in st.lines:
        orig = line.driver.preset
        line.driver.preset = lambda *a, _o=orig, _l=line, **k: (calls.append((_l.name, a)), _o(*a, **k))[1]
    return calls


def orders(st, pump):
    return [n for n in st.nozzles if n.pump == pump and n.order is not None]


def two_92(cfg):
    """ТРК 2: оба пистолета АИ-92."""
    n = cfg["lines"][0]["nozzles"][3]
    n["fuel"], n["price"] = "АИ-92", "61.50"


class Move(unittest.TestCase):
    def test_move_held_order(self):
        st, clock, events = make("confirm")
        calls = spy_presets(st)
        src = st.find(1, 1)
        order = st.preset(src, PresetKind.MONEY, Decimal(500))
        events.clear()
        dst = st.move(src, 2)
        self.assertIs(dst, st.find(2, 1))
        self.assertIsNone(src.order)
        self.assertIs(dst.order, order)
        self.assertTrue(dst.order.held)
        self.assertEqual(calls, [])
        self.assertEqual(events, [("order", src), ("order", dst), ("moved", (src, dst))])
        st.allow(dst)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1][0], dst.addr)
        fill_and_hang(st, clock, dst, 30)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pump"], 2)
        self.assertEqual(Decimal(rows[0]["amount"]), Decimal(500))

    def test_move_azt_to_iskra(self):
        st, clock, events = make("confirm")
        src = st.find(1, 2)                                         # АИ-95, АЗТ
        st.preset(src, PresetKind.VOLUME, Decimal(5))
        dst = st.move(src, 3)
        self.assertIs(dst, st.find(3, 1))
        self.assertIsNone(src.order)
        st.allow(dst)
        fill_and_hang(st, clock, dst, 30)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pump"], 3)
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal(5))
        self.assertIsNone(dst.order)

    def _refused(self, st, src, dst_pump, text, dst_number=None):
        order = src.order
        with self.assertRaises(Rejected) as cm:
            st.move(src, dst_pump, dst_number)
        self.assertEqual(str(cm.exception), text)
        self.assertIs(src.order, order)

    def _held(self, mode="confirm", tweak=None, kind=PresetKind.MONEY, value=Decimal(500)):
        st, clock, events = make(mode, tweak)
        src = st.find(1, 1)
        st.preset(src, kind, value)
        return st, src

    def test_move_refusals(self):
        # отправленный заказ (режим «авто»)
        st, src = self._held("auto")
        self._refused(st, src, 2, f"{src.title}: заказ уже отправлен на колонку — «Отменить заказ»")

        # целевая с заказом
        st, src = self._held()
        st.preset(st.find(2, 2), PresetKind.MONEY, Decimal(100))
        self.assertEqual(st.move_check(src, 2), ("есть заказ", []))
        self._refused(st, src, 2, "Перенос на ТРК 2: есть заказ")

        # заблокированная, отключённая
        st, src = self._held()
        st.block(2)
        self._refused(st, src, 2, "Перенос на ТРК 2: заблокирована")
        st.unblock(2)
        st.disable(2)
        self._refused(st, src, 2, "Перенос на ТРК 2: отключена")

        # без марки: ДТ с ТРК 2 на ТРК 1
        st, clock, events = make("confirm")
        dt = st.find(2, 2)
        st.preset(dt, PresetKind.MONEY, Decimal(500))
        self.assertEqual(st.move_check(dt, 1), ("нет ДТ", []))
        self._refused(st, dt, 1, "Перенос на ТРК 1: нет ДТ")

        # без связи
        st, src = self._held()
        cut_link(st.find(2, 1))
        st.poll_once()
        self.assertEqual(st.find(2, 1).status.state, State.OFFLINE)
        self._refused(st, src, 2, "Перенос на ТРК 2: нет связи")

        # занята (рукав назначения не в ожидании)
        st, src = self._held()
        st.find(2, 1).status = replace(st.find(2, 1).status, state=State.FINISHED)
        self._refused(st, src, 2, "Перенос на ТРК 2: занята")

        # неоплаченная постоплата на целевой
        st, src = self._held()
        st.journal.unpaid = lambda pump: {"id": 1, "amount": "100"} if pump == 2 else None
        self._refused(st, src, 2, "Перенос на ТРК 2: ждёт оплаты")

        # литровый заказ при другой цене
        st, src = self._held(kind=PresetKind.VOLUME, value=Decimal(10))
        st.find(2, 1).price = Decimal("62.00")
        self._refused(st, src, 2, "Перенос на ТРК 2: цена другая")

        # запрещён; резервуар заблокирован
        st, src = self._held()
        st.find(2, 1).forbidden = True
        self._refused(st, src, 2, "Перенос на ТРК 2: запрещён")
        st.find(2, 1).forbidden = False
        st.set_blocked_tanks({1})
        self._refused(st, src, 2, "Перенос на ТРК 2: резервуар 1 заблокирован")
        st.set_blocked_tanks(set())

        # смена закрыта
        st.sales_open = lambda: False
        self.assertEqual(st.move_check(src, 2), (SHIFT_CLOSED_TEXT, []))
        self._refused(st, src, 2, f"Перенос на ТРК 2: {SHIFT_CLOSED_TEXT}")
        st.sales_open = lambda: True

        # на ту же ТРК
        self._refused(st, src, 1, "Перенос на ТРК 1: заказ уже на этой ТРК")

        self.assertIsNone(st.find(2, 1).order)
        self.assertIs(st.move(src, 2), st.find(2, 1))               # после всех отказов — переносится

    def test_move_money_takes_new_price(self):
        st, src = self._held()
        order = src.order
        st.find(2, 1).price = Decimal("62.00")
        dst = st.move(src, 2)
        self.assertIs(dst, st.find(2, 1))
        self.assertEqual(order.price, dst.price)
        self.assertEqual(order.price, Decimal("62.00"))
        self.assertEqual(order.prepaid, Decimal(500))

    def test_move_full_tank_takes_new_price(self):
        st, src = self._held(kind=PresetKind.FULL, value=Decimal(0))
        order = src.order
        st.find(2, 1).price = Decimal("62.00")
        st.move(src, 2)
        self.assertEqual(order.price, Decimal("62.00"))

    def test_move_two_same_fuel_needs_number(self):
        st, src = self._held(tweak=two_92)
        reason, cands = st.move_check(src, 2)
        self.assertEqual(reason, "")
        self.assertEqual([n.number for n in cands], [1, 2])
        self._refused(st, src, 2, "Перенос на ТРК 2: выберите рукав")
        dst = st.move(src, 2, dst_number=2)
        self.assertIs(dst, st.find(2, 2))
        self.assertIsNone(src.order)

    def test_move_chosen_nozzle_checked(self):
        st, src = self._held(tweak=two_92)
        st.find(2, 2).forbidden = True
        self.assertEqual(st.move_check(src, 2), ("", [st.find(2, 1)]))     # один пригодный — выбирать не нужно
        self._refused(st, src, 2, "Перенос на ТРК 2: запрещён", dst_number=2)
        self._refused(st, src, 2, "Перенос на ТРК 2: нет пист. 5 АИ-92", dst_number=5)
        self.assertIs(st.move(src, 2), st.find(2, 1))


def _together(*fns, lag=None):
    """Запустить функции одновременно (барьер); вернуть итоги / исключения и признаки «поток ещё жив».
    lag — номер функции, которая стартует на 2 мс позже (иначе гонка почти всегда кончается одинаково)."""
    barrier = threading.Barrier(len(fns))
    out = [None] * len(fns)

    def body(i, fn):
        barrier.wait()
        if i == lag:
            time.sleep(0.002)
        try:
            out[i] = fn()
        except Exception as e:                  # noqa: BLE001 — итог гонки проверяет тест
            out[i] = e

    threads = [threading.Thread(target=body, args=(i, fn), daemon=True) for i, fn in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2)
    return out, [t.is_alive() for t in threads]


class MoveRaces(unittest.TestCase):
    REPEAT = 50

    def _held(self):
        st, clock, events = make("confirm")
        st.retry_pause = 0
        src = st.find(1, 1)
        return st, src, st.preset(src, PresetKind.MONEY, Decimal(500))

    def test_move_vs_stop_all(self):
        for i in range(self.REPEAT):
            st, src, order = self._held()
            calls = spy_presets(st)
            (moved, stopped), alive = _together(lambda: st.move(src, 2), st.stop_all, lag=i % 3)
            self.assertEqual(alive, [False, False])
            self.assertIsNone(stopped)
            held = orders(st, 1) + orders(st, 2)
            self.assertEqual(len(held), 1)
            self.assertIs(held[0].order, order)
            self.assertTrue(order.held)
            if isinstance(moved, Exception):
                self.assertEqual(str(moved), "Перенос на ТРК 2: заблокирована")
                self.assertIs(src.order, order)
            else:
                self.assertIs(moved.order, order)
            self.assertEqual(calls, [])

    def test_cross_moves_no_deadlock(self):
        for i in range(self.REPEAT):
            st, a, oa = self._held()
            b = st.find(2, 1)
            ob = st.preset(b, PresetKind.MONEY, Decimal(300))
            res, alive = _together(lambda: st.move(a, 2), lambda: st.move(b, 1), lag=i % 3)
            self.assertEqual(alive, [False, False])
            for r, dst in zip(res, (2, 1)):
                self.assertIsInstance(r, Rejected)
                self.assertEqual(str(r), f"Перенос на ТРК {dst}: есть заказ")
            self.assertIs(a.order, oa)
            self.assertIs(b.order, ob)

    def test_cross_moves_one_held(self):
        """Удержанный только на ТРК 1: встречный перенос 2→1 либо отказан (на ТРК 2 ещё нет заказа), либо вернул
        заказ обратно; замки не сцепляются, заказ один и удержан."""
        for i in range(self.REPEAT):
            st, a, oa = self._held()
            b = st.find(2, 1)
            res, alive = _together(lambda: st.move(a, 2), lambda: st.move(b, 1), lag=i % 3)
            self.assertEqual(alive, [False, False])
            self.assertIs(res[0], b)
            held = orders(st, 1) + orders(st, 2)
            self.assertEqual(len(held), 1)
            self.assertIs(held[0].order, oa)
            self.assertIs(held[0], a if res[1] is a else b)
            self.assertTrue(oa.held)

    def test_move_vs_allow(self):
        for i in range(self.REPEAT):
            st, src, order = self._held()
            calls = spy_presets(st)
            (allowed, moved), alive = _together(lambda: st.allow(src), lambda: st.move(src, 2), lag=i % 3)
            self.assertEqual(alive, [False, False])
            if isinstance(moved, Exception):
                self.assertIsNone(allowed)
                self.assertEqual(str(moved), f"{src.title}: заказ уже отправлен на колонку — «Отменить заказ»")
                self.assertIs(src.order, order)
                self.assertFalse(order.held)
                self.assertEqual([c[1][0] for c in calls], [src.addr])
            else:
                self.assertIsInstance(allowed, Rejected)
                self.assertIsNone(src.order)
                self.assertIs(moved.order, order)
                self.assertTrue(order.held)
                self.assertEqual(calls, [])

    def test_move_vs_preset_on_target(self):
        for i in range(self.REPEAT):
            st, src, order = self._held()
            target = st.find(2, 2)
            (moved, other), alive = _together(lambda: st.move(src, 2),
                                              lambda: st.preset(target, PresetKind.MONEY, Decimal(100)),
                                              lag=i % 3)
            self.assertEqual(alive, [False, False])
            self.assertEqual(len(orders(st, 2)), 1)
            self.assertEqual(sum(isinstance(r, Rejected) for r in (moved, other)), 1)
            if isinstance(moved, Rejected):
                self.assertEqual(str(moved), "Перенос на ТРК 2: есть заказ")
                self.assertIs(src.order, order)
                self.assertIsNotNone(target.order)
            else:
                self.assertIs(moved.order, order)
                self.assertIsNone(target.order)


if __name__ == "__main__":
    unittest.main()
