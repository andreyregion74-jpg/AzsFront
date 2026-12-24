"""Служба приёма наличных на эмуляторе: приём, отказы, обрывы, неисправности, завершение, поток."""

import sqlite3
import threading
import time
import unittest
from decimal import Decimal
from unittest import mock

from azsfront.cashin import ccnet as cc
from azsfront.cashin.model import AcceptorError
from azsfront.cashin.service import make_cashin
from azsfront.controller import Journal
from tests.cashin_helpers import Rig


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.r = Rig().ready()
        self.done = []

    def finish(self, seconds=20):
        self.r.svc.finish_session(lambda total, err: self.done.append((total, err)))
        self.assertTrue(self.r.run(seconds, lambda: self.done))
        return self.done[-1]

    def put(self, amount, seconds=3):
        self.assertTrue(self.r.emu.insert(amount))
        self.r.run(seconds)

    def test_ready_and_closed_outside_session(self):
        st = self.r.svc.status()
        self.assertEqual((st.online, st.ready, st.model, st.text), (True, True, "EMUL-RU0001", "готов"))
        self.assertIn(Decimal(5000), st.denominations)
        self.assertFalse(self.r.emu.insert(100))                # вне сеанса купюры не берёт

    def test_several_bills(self):
        self.r.svc.start_session()
        self.r.run()
        for a in (500, 100, 1000):
            self.put(a)
        self.assertEqual(self.r.svc.accepted, Decimal(1600))
        self.assertEqual([d for _, d in self.r.names("credited")], [(500, 500), (100, 600), (1000, 1600)])
        self.assertEqual(self.finish(), (Decimal(1600), None))
        self.assertEqual(self.r.emu.cassette, [500, 100, 1000])
        self.assertFalse(self.r.emu.insert(100))
        self.assertFalse(self.r.svc.busy)

    def test_no_money_before_stacked(self):
        self.r.svc.start_session()
        self.r.run()
        self.r.emu.insert(500)
        self.assertTrue(self.r.run(3, lambda: self.r.states() == [(500, "stacking")]))
        self.assertEqual(self.r.svc.accepted, 0)
        self.r.run()
        self.assertEqual(self.r.svc.accepted, 500)

    def test_limit(self):
        self.r.svc.start_session(limit=1000)
        self.r.run()
        self.put(500)
        self.put(1000)
        self.assertEqual((self.r.svc.accepted, self.r.emu.returned), (500, [1000]))
        self.assertEqual(self.r.states(), [(500, "credited"), (1000, "returned")])
        self.put(500)
        self.assertEqual(self.r.svc.accepted, 1000)

    def test_session_limit_not_above_config(self):
        self.r.svc.start_session(limit=99999)
        self.r.run()
        self.put(5000)
        self.put(50)
        self.assertEqual(self.r.emu.returned, [50])

    def test_mask_not_trusted(self):
        """Приёмник понял маску иначе и пропустил запрещённую купюру — программа её возвращает."""
        r = Rig({"denominations": [100]}).ready()
        r.svc.start_session()
        r.run()
        r.emu.mask = 0xFFFFFF
        r.emu.insert(500)
        r.run(3)
        self.assertEqual((r.emu.cassette, r.emu.returned, r.svc.accepted), ([], [500], 0))

    def test_foreign_currency(self):
        r = Rig({"currency_codes": ["USD"]})
        r.run(20)
        self.assertFalse(r.svc.ready)
        with self.assertRaises(AcceptorError):
            r.svc.start_session()

    def test_second_session_refused(self):
        self.r.svc.start_session()
        self.assertRaises(AcceptorError, self.r.svc.start_session)

    def test_finish_while_bill_moves(self):
        self.r.svc.start_session()
        self.r.run()
        self.r.emu.insert(500)
        self.r.svc.step()                                       # «принимает»
        self.assertEqual(self.finish(), (Decimal(0), None))
        self.assertEqual((self.r.emu.returned, self.r.emu.cassette), ([500], []))

    def test_finish_while_stacking_counts_bill(self):
        self.r.svc.start_session()
        self.r.run()
        self.r.emu.insert(500)
        self.r.run(3, lambda: self.r.states() == [(500, "stacking")])
        self.assertEqual(self.finish(), (Decimal(500), None))

    def test_lost_answers(self):
        """Потеря любого одного-двух ответов не удваивает и не теряет купюру."""
        for skip in range(12):
            for lost in (1, 2):
                with self.subTest(skip=skip, lost=lost):
                    r = Rig().ready()
                    r.svc.start_session()
                    r.run()
                    r.emu.insert(500)
                    for _ in range(skip):
                        r.svc.step()
                        r.t += 0.2
                    r.emu.lose = lost
                    r.run(6)
                    self.assertEqual((r.svc.accepted, r.emu.cassette, r.states()), (500, [500], [(500, "credited")]))

    def test_lost_ack_repeats_event(self):
        """Приёмник не получил подтверждение и повторяет «в кассете» — купюра зачтена один раз."""
        self.r.svc.start_session()
        self.r.run()
        self.r.emu.insert(500)
        self.r.run(3, lambda: self.r.states() == [(500, "stacking")])
        self.r.emu.lose_acks = 10
        self.r.run(5)
        self.assertEqual((self.r.svc.accepted, self.r.states()), (500, [(500, "credited")]))
        self.assertTrue(self.r.svc.ready)

    def test_stack_refused_three_times_returns_bill(self):
        self.r.svc.start_session()
        self.r.run()
        with mock.patch.object(self.r.svc.acceptor, "stack", side_effect=AcceptorError("nak", "30")) as stack:
            self.put(500, 5)
            self.assertEqual(stack.call_count, 3)
        self.assertEqual((self.r.emu.returned, self.r.states()), ([500], [(500, "returned")]))
        self.assertTrue(self.r.svc.ready)

    def test_db_refuses_before_stack(self):
        self.r.svc.start_session()
        self.r.run()
        with mock.patch.object(self.r.journal, "stacking", side_effect=sqlite3.OperationalError("диск")):
            self.put(500)
        self.assertEqual((self.r.emu.returned, self.r.emu.cassette, self.r.svc.accepted), ([500], [], 0))

    def test_db_refuses_after_stacked(self):
        """Купюра в кассете, база не пишет: запись повторяется, вторая купюра до этого не берётся."""
        self.r.svc.start_session()
        self.r.run()
        with mock.patch.object(self.r.journal, "credit", side_effect=sqlite3.OperationalError("диск")), \
                mock.patch("traceback.print_exc"):
            self.put(500, 20)
            self.assertEqual(self.r.states(), [(500, "stacking")])
            self.put(100)
            self.assertEqual(self.r.emu.returned, [100])
        self.r.run()
        self.assertEqual(self.r.svc.accepted, 500)
        self.assertEqual(self.r.states()[0], (500, "credited"))

    def test_link_cut_in_session(self):
        self.r.svc.start_session()
        self.r.run()
        self.put(500)
        self.r.emu.command("cut")
        self.r.run(10)
        self.assertEqual(len(self.r.names("offline")), 1)
        self.assertFalse(self.r.svc.ready)
        self.r.emu.command("link")
        self.assertTrue(self.r.run(20, lambda: self.r.svc.ready))
        self.r.run()
        self.put(100)
        self.assertEqual(self.r.svc.accepted, 600)

    def test_power_cycle_in_session(self):
        self.r.svc.start_session()
        self.r.run()
        self.put(500)
        self.r.emu.command("power off")
        self.r.emu.command("power on")                          # быстрее, чем «нет связи»
        self.r.run(10)
        self.put(100)
        self.assertEqual((self.r.svc.accepted, self.r.emu.cassette), (600, [500, 100]))

    def test_finish_when_offline(self):
        self.r.svc.start_session()
        self.r.run()
        self.put(500)
        self.r.emu.command("cut")
        self.r.run(3)
        self.assertEqual(self.finish(2), (Decimal(500), None))

    def test_offline_while_stacking_is_disputed(self):
        self.r.svc.start_session()
        self.r.run()
        self.r.emu.insert(500)
        self.r.run(3, lambda: self.r.states() == [(500, "stacking")])
        self.r.emu.command("cut")
        self.assertEqual(self.finish(30), (Decimal(0), None))
        self.assertEqual(self.r.states(), [(500, "disputed")])
        self.r.emu.command("link")
        self.r.run(20)
        self.assertEqual(self.r.states(), [(500, "disputed")])  # позднее «в кассете» вторую запись не создаёт

    def test_faults(self):
        self.r.svc.start_session()
        self.r.run()
        self.put(500)
        for on, off in (("jam", "clear"), ("cassette out", "cassette in"), ("cassette full", "cassette in")):
            with self.subTest(on):
                self.r.events.clear()
                self.r.emu.command(on)
                self.r.run()
                self.assertFalse(self.r.svc.ready)
                self.assertEqual(len(self.r.names("fault")), 1)
                self.r.emu.command(off)
                self.assertTrue(self.r.run(20, lambda: self.r.svc.ready))
        self.assertEqual(self.r.svc.accepted, 500)

    def test_fault_finish(self):
        self.r.svc.start_session()
        self.r.run()
        self.put(500)
        self.r.emu.command("jam")
        self.r.run()
        self.assertEqual(self.finish(2), (Decimal(500), None))

    def test_fake(self):
        self.r.svc.start_session()
        self.r.run()
        self.r.emu.command("fake")
        self.r.run()
        self.assertEqual(self.r.names("rejected"), [("rejected", "не прошла проверку")])

    def test_acceptor_ignores_escrow(self):
        self.r.svc.start_session()
        self.r.run()
        self.r.emu.command("noescrow")
        self.put(500)
        self.assertEqual((self.r.svc.accepted, self.r.states()), (0, [(500, "disputed")]))
        self.assertFalse(self.r.svc.ready)
        self.assertIn("без разрешения", self.r.svc.status().text)
        self.assertFalse(self.r.emu.insert(100))

    def test_cassette_counter_blocks(self):
        r = Rig({"cassette_capacity": 2, "cassette_warn": 1}).ready()
        r.svc.start_session()
        r.run()
        for _ in range(2):
            r.emu.insert(100)
            r.run(3)
        self.assertFalse(r.svc.ready)
        self.assertIn("кассета полна", r.svc.status().text)
        self.assertFalse(r.emu.insert(100))
        r.svc.reset_cassette("Иванов")
        r.run()
        self.assertTrue(r.svc.ready)

    def test_missing_denominations(self):
        self.assertEqual(self.r.svc.missing(), [])
        self.assertEqual(Rig({"denominations": [100, 300]}).ready().svc.missing(), [Decimal(300)])

    def test_resolve(self):
        self.test_offline_while_stacking_is_disputed()
        bid = self.r.journal.disputed()[0]["id"]
        self.assertTrue(self.r.svc.resolve(bid, True, "Иванов"))
        self.assertFalse(self.r.svc.resolve(bid, True, "Иванов"))

    def test_subscriber_error_is_harmless(self):
        self.r.svc.on_event = mock.Mock(side_effect=RuntimeError("окно"))
        with mock.patch("traceback.print_exc"):
            self.r.svc.start_session()
            self.r.run()
            self.put(500)
        self.assertEqual(self.r.svc.accepted, 500)


class ThreadTest(unittest.TestCase):
    def test_no_driver(self):
        self.assertIsNone(make_cashin({}, Journal(":memory:")))
        with self.assertRaises(ValueError):
            make_cashin({"cash_acceptor": {"driver": "xyz"}}, Journal(":memory:"))

    def test_real_thread_and_stop(self):
        svc = make_cashin({"cash_acceptor": {"driver": "ccnet", "port": "emulator"}}, Journal(":memory:"))
        credited = threading.Event()
        svc.on_event = lambda kind, data: credited.set() if kind == "credited" else None
        svc.start()
        self.addCleanup(svc.stop)
        self.assertTrue(self.wait(lambda: svc.ready))
        sid = svc.start_session()
        self.assertTrue(self.wait(lambda: svc.emulator.insert(500)))
        self.assertTrue(credited.wait(5))
        with mock.patch.object(svc.acceptor, "close", wraps=svc.acceptor.close) as close:
            self.assertTrue(svc.stop())
            close.assert_called()                               # порт освобождён
        self.assertEqual(svc.journal.session(sid)["state"], "interrupted")
        self.assertEqual(svc.journal.session(sid)["total"], 500)
        self.assertTrue(svc.stop())

    @staticmethod
    def wait(cond, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False


if __name__ == "__main__":
    unittest.main()
