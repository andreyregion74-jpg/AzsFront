"""Эмулятор купюроприёмника: приём, возврат, повтор событий, неисправности, питание, стенд."""

import unittest
from decimal import Decimal

from azsfront.cashin import ccnet as cc
from azsfront.cashin.ccnet import CcnetAcceptor
from azsfront.cashin.emul import CcnetEmulator
from azsfront.cashin.model import AcceptorError
from azsfront.emulator_server import CashinBench
from azsfront.transport import LoopTransport


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.emu = CcnetEmulator(clock=self.clock)
        self.drv = CcnetAcceptor(LoopTransport(self.emu.handle))

    def poll(self, dt=1.0):
        self.clock.t += dt
        return self.drv.poll()

    def ready(self, *amounts):
        self.drv.reset()
        self.assertEqual(self.poll(0.1).code, cc.INITIALIZE)
        self.assertEqual(self.poll(5).code, cc.DISABLED)
        table = self.drv.bill_table()
        self.drv.enable([i for i, b in table.items() if not amounts or b.amount in amounts])
        self.assertEqual(self.poll().code, cc.IDLE)


class EmulatorTest(Base):
    def test_power_up_needs_reset(self):
        self.assertEqual(self.poll().code, cc.POWER_UP)
        self.assertEqual(self.poll(100).code, cc.POWER_UP)
        self.assertFalse(self.emu.insert(500))
        self.ready()

    def test_stack(self):
        self.ready()
        self.assertTrue(self.emu.insert(500))
        self.assertEqual(self.poll(0.1).code, cc.ACCEPTING)
        ev = self.poll()
        self.assertEqual(ev.code, cc.ESCROW)
        self.assertEqual(self.drv.bill_table()[ev.data].amount, Decimal(500))
        self.assertEqual(self.emu.cassette, [])
        self.drv.stack()
        self.assertEqual(self.poll(0.1).code, cc.STACKING)
        self.assertEqual(self.poll(), type(ev)(cc.STACKED, ev.data))
        self.assertEqual(self.poll().code, cc.IDLE)
        self.assertEqual(self.emu.cassette, [500])

    def test_return_and_escrow_timeout(self):
        self.ready()
        self.emu.insert(100)
        self.poll()
        self.drv.return_bill()
        self.assertEqual(self.poll().code, cc.RETURNED)
        self.assertEqual(self.emu.returned, [100])
        self.emu.insert(200)
        self.assertEqual(self.poll().code, cc.ESCROW)
        self.assertEqual(self.poll(15).code, cc.RETURNING)
        self.assertEqual(self.poll().code, cc.RETURNED)       # программа молчала — купюра вернулась сама

    def test_event_repeats_until_ack(self):
        self.ready()
        self.emu.insert(100)
        self.poll()
        self.drv.stack()
        self.clock.t += 1
        for _ in range(3):                                      # опрос без подтверждения
            self.assertEqual(cc.unframe(self.emu.handle(cc.frame(b"\x33")))[0], cc.STACKED)
        self.assertEqual(self.poll().code, cc.STACKED)
        self.assertEqual(self.poll().code, cc.IDLE)
        self.assertEqual(self.emu.cassette, [100])

    def test_mask_and_fake(self):
        self.ready(Decimal(100))
        self.emu.insert(500)
        self.assertEqual((self.poll().code, self.emu.returned), (cc.REJECTING, [500]))
        self.emu.command("fake")
        self.assertEqual(self.poll(), type(self.poll())(cc.REJECTING, 0x66))

    def test_stack_without_bill_is_illegal(self):
        self.ready()
        with self.assertRaises(AcceptorError):
            self.drv.stack()

    def test_bad_crc_gets_nak(self):
        self.assertEqual(self.emu.handle(cc.frame(b"\x33")[:-1] + b"\x00"), cc.frame(b"\xFF"))

    def test_faults(self):
        self.ready()
        for on, off, code in (("jam", "clear", cc.JAM), ("cassette out", "cassette in", cc.CASSETTE_OUT),
                              ("cassette full", "cassette in", cc.FULL)):
            with self.subTest(on):
                self.emu.command(on)
                self.assertEqual(self.poll().code, code)
                self.assertFalse(self.emu.insert(100))
                self.emu.command(off)
                self.assertEqual(self.poll().code, cc.IDLE)

    def test_cut_and_lose(self):
        self.ready()
        self.emu.command("cut")
        self.assertRaises(AcceptorError, self.drv.poll)
        self.emu.command("link")
        self.emu.command("lose 1")
        self.assertRaises(AcceptorError, self.drv.poll)
        self.assertEqual(self.poll().code, cc.IDLE)

    def test_power_loss_places(self):
        for stage, code, cassette, returned in (("escrow", cc.POWER_UP_VALIDATOR, [], [100]),
                                                ("stacking", cc.POWER_UP_STACKER, [100], [])):
            with self.subTest(stage):
                self.setUp()
                self.ready()
                self.emu.insert(100)
                self.poll()
                if stage == "stacking":
                    self.drv.stack()
                    self.poll(0.1)
                self.emu.command("power off")
                self.assertRaises(AcceptorError, self.drv.poll)
                self.emu.command("power on")
                self.assertEqual(self.poll().code, code)
                self.drv.reset()
                self.poll(5)
                self.poll()
                self.assertEqual((self.emu.cassette, self.emu.returned), (cassette, returned))

    def test_noescrow(self):
        self.ready()
        self.emu.command("noescrow")
        self.emu.insert(100)
        self.assertEqual(self.poll().code, cc.STACKING)
        self.assertEqual(self.poll().code, cc.STACKED)

    def test_unknown_command(self):
        self.assertRaises(ValueError, self.emu.command, "взлететь")


class BenchTest(unittest.TestCase):
    def test_bytes_in_pieces_and_link(self):
        log, sent = [], []
        bench = CashinBench("tcp://127.0.0.1:0", log=log.append)
        raw = cc.frame(b"\x33")
        bench.handle_bytes(raw[:3], sent.append)
        self.assertEqual(sent, [])
        bench.handle_bytes(raw[3:], sent.append)
        self.assertEqual(sent, [cc.frame(b"\x10")])
        bench.command("cut")
        bench.handle_bytes(raw, sent.append)
        self.assertEqual(len(sent), 1)
        bench.command("взлететь")
        self.assertIn("ошибка", log[-1])


if __name__ == "__main__":
    unittest.main()
