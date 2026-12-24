"""Автозакрытие недолива: срок `close_timeout` основания, сброс отсчёта, гонки с оператором, журнал."""

import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import CLOSE_RETRY_SECONDS, Journal, Station  # noqa: E402
from azsfront.protocols.common import PresetKind, ProtocolError, Rejected, State  # noqa: E402
from azsfront.stationcfg import runtime  # noqa: E402
from azsfront.testing.harness import _azt_line, _iskra_line, _livny_line, _nz, _pde_line, _base  # noqa: E402

CASH, CARD = "наличные", "банковская карта"
LINES = {
    "azt": lambda: _azt_line("АЗТ", [_nz(1, 1, 1, "АИ-92"), _nz(2, 1, 2, "АИ-95")]),
    "azt8": lambda: {**_azt_line("АЗТ", [_nz(1, 1, 1, "АИ-92")]), "topup_mode": "confirm_first"},
    "iskra": lambda: _iskra_line("Искра", [_nz(1, 1, 1, "АИ-92")]),
    "pde": lambda: _pde_line("PDE", [_nz(11, 1, 1, "АИ-92")]),
    "livny": lambda: _livny_line("Ливны", [_nz(1, 1, 1, "АИ-92")]),
}


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Rig:
    def __init__(self, test, line="azt", timeout=30, payment=CASH, mode=None, **config):
        self.clock, self.events = Clock(), []
        cfg = _base()
        cfg["lines"] = [LINES[line]()]
        cfg["workstation"]["start_mode"] = "auto"
        cfg.update(config)
        p = cfg["payments"][payment]
        p.pop("close_timeout", None)
        if timeout is not None:
            p["close_timeout"] = timeout
        if mode:
            p["close_confirm"] = mode
        self.payment = payment
        self.st = Station(runtime(cfg), Journal(":memory:"), clock=self.clock)
        test.addCleanup(self.st.journal.close)
        self.st.retry_pause = 0
        self.st.on_event = lambda kind, data: self.events.append((kind, data))
        for ln in self.st.lines:
            ln.open()
        self.st.poll_once()
        self.nz = self.st.nozzles[0]
        self.emu = self.nz.line.emulator

    def run(self, seconds, step=0.5):
        end = self.clock.t + seconds
        while self.clock.t < end:
            self.clock.t += step
            self.st.poll_once()

    def order(self, value="20", kind=PresetKind.VOLUME, **kw):
        return self.st.preset(self.nz, kind, D(value), payment=self.payment, **kw)

    def underfill(self, value="20", kind=PresetKind.VOLUME, seconds=4, **kw):
        """Заказ, налив меньше дозы, кран повешен; продажа ждёт (или уже закрыта, если срок 0)."""
        self.order(value, kind, **kw)
        self.st.poll_once()
        self.emu.lift(self.nz.addr)
        self.run(seconds)
        self.emu.hang(self.nz.addr)
        self.run(1)
        return self

    @property
    def rows(self):
        return list(reversed(self.st.journal.recent()))


class CloseTest(unittest.TestCase):
    def check_closed(self, r):
        self.assertEqual(len(r.rows), 1)
        row = r.rows[0]
        self.assertEqual((row["auto_closed"], row["underfilled"], row["refund_done"] or ""), ("1", "1", ""))
        self.assertGreater(D(row["refund"]), 0)
        self.assertFalse(r.nz.awaiting)
        self.assertIsNone(r.nz.order)
        r.run(1)
        self.assertIn(r.nz.status.state, (State.IDLE, State.CALLING))
        r.order("5")                                        # пост свободен — принимает новый заказ
        return row

    def test_every_protocol(self):
        for line in LINES:
            for payment in (CASH, CARD):
                with self.subTest(line=line, payment=payment):
                    r = Rig(self, line, payment=payment).underfill()
                    self.assertTrue(r.nz.awaiting)
                    r.run(27)
                    self.assertEqual(r.rows, [])            # срок ещё не вышел
                    self.assertLessEqual(r.nz.close_left, 3)
                    r.run(4)
                    row = self.check_closed(r)
                    paid = (D("20") * r.nz.price).quantize(D("0.01"))
                    self.assertEqual(D(row["refund"]), paid - D(row["amount"]))

    def test_no_key_waits_forever(self):
        for payment in (CASH, CARD):
            r = Rig(self, timeout=None, payment=payment).underfill()
            r.run(1000, step=5)
            self.assertTrue(r.nz.awaiting)
            self.assertIsNone(r.nz.close_left)
            self.assertEqual(r.rows, [])
            r.st.cancel(r.nz)                               # оператор закрывает как раньше
            self.assertEqual(r.rows[0]["auto_closed"], "")

    def test_bad_value_waits(self):
        for bad in (-1, 601, "30", True, 1.5):
            r = Rig(self, timeout=bad).underfill()
            r.run(700, step=5)
            self.assertTrue(r.nz.awaiting, bad)

    def test_zero_closes_at_once(self):
        for line in LINES:
            with self.subTest(line=line):
                r = Rig(self, line, timeout=0, payment=CARD, mode="never").underfill()
                self.check_closed(r)

    def test_money_order(self):
        r = Rig(self).underfill("1000", PresetKind.MONEY, prepaid=D("1000"))
        r.run(31)
        row = self.check_closed(r)
        self.assertEqual(D(row["refund"]), D("1000") - D(row["amount"]))

    def test_full_dose_with_always(self):
        r = Rig(self, mode="always")
        r.order("3")
        r.emu.lift(1)
        r.run(5)
        r.emu.hang(1)
        r.run(1)
        self.assertTrue(r.nz.awaiting)
        r.run(31)
        self.assertEqual((r.rows[0]["auto_closed"], r.rows[0]["underfilled"], D(r.rows[0]["volume"])), ("1", "", D(3)))

    def test_nothing_poured_is_recorded(self):
        for line in ("azt", "azt8", "iskra"):
            with self.subTest(line=line):
                r = Rig(self, line)
                r.order("1000", PresetKind.MONEY, prepaid=D("1000"))
                r.st.poll_once()
                r.emu.lift(1)
                r.emu.hang(1)
                r.run(1)
                self.assertTrue(r.nz.awaiting)
                r.run(31)
                self.assertEqual([(D(x["volume"]), D(x["amount"]), D(x["refund"]), x["auto_closed"]) for x in r.rows],
                                 [(0, 0, 1000, "1")])

    def test_operator_zero_not_recorded(self):
        r = Rig(self)
        r.order("10")
        r.st.poll_once()
        r.emu.lift(1)
        r.emu.hang(1)
        r.run(1)
        r.st.cancel(r.nz)
        self.assertEqual(r.rows, [])

    def test_tech_waits(self):
        r = Rig(self, payment="технологический отпуск", mode="underfill").underfill()
        r.run(100, step=5)
        self.assertTrue(r.nz.awaiting)


class CountdownTest(unittest.TestCase):
    def restarted(self, r):
        """Помеха снята: идёт полный срок заново."""
        r.run(28)
        self.assertEqual(r.rows, [])
        r.run(4)
        self.assertEqual(len(r.rows), 1)

    def test_nozzle_lifted(self):
        for line in ("azt8", "iskra", "livny"):     # АЗТ до «8» и PDE о кране после налива не сообщают
            with self.subTest(line=line):
                r = Rig(self, line).underfill()
                r.run(20)
                r.emu.lift(r.nz.addr)
                r.run(100)
                self.assertEqual(r.rows, [])
                self.assertIsNone(r.nz.close_left)
                r.emu.hang(r.nz.addr)
                self.restarted(r)

    def test_link_lost(self):
        r = Rig(self).underfill()
        r.run(20)
        real, r.nz.line.driver.poll = r.nz.line.driver.poll, lambda addr: (_ for _ in ()).throw(ProtocolError("нет ответа"))
        r.run(100)
        self.assertEqual(r.rows, [])
        r.nz.line.driver.poll = real
        self.restarted(r)

    def test_blocked_post(self):
        r = Rig(self).underfill()
        r.run(20)
        r.st.block(1)
        r.run(100)
        self.assertEqual(r.rows, [])
        r.st.unblock(1)
        self.restarted(r)

    def test_topup_then_second_underfill(self):
        for line in ("azt", "iskra", "livny"):
            with self.subTest(line=line):
                r = Rig(self, line).underfill()
                r.run(29)
                r.st.resume(r.nz)
                r.emu.lift(r.nz.addr)
                r.run(4)                                    # Ливны запускают насос с задержкой
                self.assertEqual(r.nz.status.state, State.FUELING)
                r.emu.hang(r.nz.addr)
                r.run(1)
                self.restarted(r)


class RaceTest(unittest.TestCase):
    def lock_race(self, r, action):
        """Оператор успел, пока опрос ждал замок поста."""
        r.run(28)
        real = r.st._lock

        def lock(pump):
            r.st._lock = real
            action()
            return real(pump)
        r.st._lock = lock
        r.run(4)

    def test_topup_wins(self):
        r = Rig(self).underfill()
        finished = []
        real = r.nz.line.driver.finish
        r.nz.line.driver.finish = lambda addr: finished.append(addr) or real(addr)
        self.lock_race(r, lambda: (r.emu.lift(1), r.st.resume(r.nz)))
        self.assertEqual((finished, r.rows), ([], []))
        self.assertIsNotNone(r.nz.order)

    def test_cancel_wins(self):
        r = Rig(self).underfill()
        self.lock_race(r, lambda: r.st.cancel(r.nz))
        self.assertEqual([x["auto_closed"] for x in r.rows], [""])

    def test_close_wins(self):
        r = Rig(self).underfill()
        r.run(31)
        r.st.cancel(r.nz)                                   # опоздавшая «Отменить заказ» — ничего
        with self.assertRaises((Rejected, ProtocolError)):
            r.st.resume(r.nz)
        self.assertEqual(len(r.rows), 1)

    def test_lifted_just_before_close(self):
        """Кран сняли после последнего опроса: перед закрытием колонка опрашивается ещё раз."""
        r = Rig(self, "iskra").underfill()
        real, polls = r.nz.line.driver.poll, []

        def poll(addr):
            if polls and polls[-1] == r.clock.t:            # второй опрос за тот же проход — перед закрытием
                r.emu.lift(addr)
            polls.append(r.clock.t)
            return real(addr)
        r.nz.line.driver.poll = poll
        r.run(33)
        self.assertEqual(len(polls) - len(set(polls)), 1)
        self.assertEqual(r.rows, [])
        self.assertTrue(r.nz.awaiting)

    def test_failed_finish_retries_rarely(self):
        r = Rig(self).underfill()
        real, calls = r.nz.line.driver.finish, []

        def broken(addr):
            calls.append(r.clock.t)
            if len(calls) < 3:
                raise ProtocolError("нет ответа")
            return real(addr)
        r.nz.line.driver.finish = broken
        r.run(31 + 3 * CLOSE_RETRY_SECONDS)
        self.assertEqual(len(calls), 3)
        self.assertGreaterEqual(calls[1] - calls[0], CLOSE_RETRY_SECONDS)
        self.assertEqual(len([1 for k, _ in r.events if k == "error"]), 2)
        self.assertEqual(len(r.rows), 1)


class JournalTest(unittest.TestCase):
    def test_old_base_gets_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "j.db"
            Journal(path).close()
            db = sqlite3.connect(path)
            db.execute("ALTER TABLE fills DROP COLUMN auto_closed")
            db.commit()
            db.close()
            j = Journal(path)
            self.assertIn("auto_closed", {x[1] for x in j.db.execute("PRAGMA table_info(fills)")})
            j.close()


if __name__ == "__main__":
    unittest.main()
