"""PDE: кадры и контрольная сумма по живому обмену с колонками (2026-10-16), имитатор колонки."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.emulator import PdeEmulator  # noqa: E402
from azsfront.emulator_server import FrameSplitter  # noqa: E402
from azsfront.protocols import pde  # noqa: E402

H = bytes.fromhex


class Frames(unittest.TestCase):
    def test_live_frames(self):
        # кадры из лога 2026-10-16_13-29-58_COM13 (байты как на линии, 7 бит)
        self.assertEqual(pde.encode(3, "A0003073065102"), H("16 16 23 02 41 30 30 30 33 30 37 33 30 36 35 31 30 32 03 02 51"))
        self.assertEqual(pde.encode(3, "s1131"), H("16 16 23 02 73 31 31 33 31 03 01 3E"))
        self.assertEqual(pde.encode(3, "x110000595822 45".replace(" ", "")),
                         H("16 16 23 02 78 31 31 30 30 30 30 35 39 35 38 32 32 34 35 03 03 47"))
        self.assertEqual(pde.encode(1, "e00"), H("16 16 21 02 65 30 30 03 00 4A"))
        self.assertEqual(pde.encode_ctrl(2, pde.ENQ), H("16 16 22 05"))

    def test_split_stream(self):
        raw = H("16 16 23 06 16 16 24 05 16 16 24 18 16 16 23 02 41 30 30 30 33 30 37 33 30 36 35 31 30 32 03 02 51")
        bad = bytearray(pde.encode(1, "S"))
        bad[-1] ^= 1
        sp = FrameSplitter("pde")
        res = sp.feed(raw[:10]) + sp.feed(raw[10:] + bytes(bad))
        self.assertEqual([e for _, e in res][:4], ["", "", "", ""])
        self.assertEqual(pde.decode(res[3][0]).text, "A0003073065102")
        self.assertIn("КС", res[4][1])


class Emulator(unittest.TestCase):
    def setUp(self):
        self.t = 0.0
        self.emu = PdeEmulator([3], products={1: 2, 2: 1}, clock=lambda: self.t)

    def poll(self, trk=3):
        """ENQ до CAN: все сообщения колонки."""
        out = []
        for _ in range(20):
            ans = self.emu.handle(pde.encode_ctrl(trk, pde.ENQ))
            if ans == pde.encode_ctrl(trk, pde.CAN):
                return out
            out.append(pde.decode(ans).text)
        return out

    def cmd(self, text, trk=3):
        self.assertEqual(self.emu.handle(pde.encode(trk, text)), pde.encode_ctrl(trk, pde.ACK))

    def test_recorded_sale(self):
        """Записанная продажа ТРК 3 13:32–13:37: доза 30,73 л АИ-95 по 65,10."""
        self.emu.lift(3, 1)
        self.assertEqual(self.poll(), ["s1121"])
        self.cmd("X11")
        self.assertEqual(self.poll(), ["x11000010100000"])
        self.cmd("A0003073065102")
        msgs = self.poll()
        self.assertEqual(msgs[0], "s1131")
        self.assertTrue(msgs[1].startswith("d1011000000000000"))
        self.t += 100                                   # 0,8 л/с — доза кончится
        msgs = self.poll()
        self.assertEqual(msgs, ["d1011200052003073" + "6510", "s1140"])
        self.cmd("D")
        self.cmd("S")
        self.assertEqual(self.poll(), ["d10112000520030736510", "s1140", "e00"])
        self.cmd("X11")
        self.assertEqual(self.poll(), ["x11000010103073"])
        for c in ("C2", "C5", "C6"):
            self.cmd(c)
        self.assertEqual(self.poll()[-1], "s1121")    # кран ещё снят
        self.emu.hang(3)
        self.assertEqual(self.poll(), ["s1110"])

    def test_wrong_product_code(self):
        """Код топлива в колонке не совпал с присланным — колонка не включается."""
        self.emu.products = {1: 1, 2: 2}
        self.emu.lift(3, 1)
        self.poll()
        self.cmd("A0003073065102")
        self.assertEqual(self.poll(), [])
        self.assertTrue(any("НЕ включится" in x for x in self.emu.notes))

    def test_block_unblock(self):
        self.cmd("C0")
        self.assertEqual(self.poll(), ["s1100"])
        self.cmd("A0001000065102")
        self.assertEqual(self.poll(), [])
        self.cmd("C1")
        self.assertEqual(self.poll(), ["s1110"])

    def test_nak_repeats(self):
        self.emu.lift(3, 2)
        first = self.emu.handle(pde.encode_ctrl(3, pde.ENQ))
        self.assertEqual(self.emu.handle(pde.encode_ctrl(3, pde.NAK)), first)

    def test_price_one_decimal(self):
        emu = PdeEmulator([1], price_decimals=1, clock=lambda: self.t)
        emu.lift(1, 1)
        emu.handle(pde.encode(1, "A0000100010552"))     # 1 л по 105,5
        self.assertEqual(emu.nozzles[1].price, Decimal("105.5"))
        self.assertTrue(emu._d(emu.nozzles[1]).endswith("1055"))

    def test_extended_preset(self):
        """Расширенный протокол, кадры 2026-10-17: ТРК1 1000 л по 180,1 (1 знак), ТРК2 5,56 л по 180,10."""
        emu = PdeEmulator([1, 2], products={1: 1, 2: 2}, extended=True, price_decimals=1, clock=lambda: self.t)
        emu.lift(1, 1)
        emu.handle(pde.encode(1, "A00010000000018011"))
        n = emu.nozzles[1]
        self.assertEqual((n.state, n.dose, n.price), ("3", Decimal("1000.00"), Decimal("180.1")))
        self.assertEqual(len(emu._d(n)), 1 + 4 + 8 + 8 + 6)
        emu.pdec = 2
        emu.products = {1: 3}
        emu.lift(2, 1)
        emu.handle(pde.encode(2, "A00000055600180103"))
        self.assertEqual((emu.nozzles[2].dose, emu.nozzles[2].price), (Decimal("5.56"), Decimal("180.10")))


class BenchState(unittest.TestCase):
    def test_transaction_survives_restart(self):
        """Номер транзакции не должен идти назад."""
        import tempfile
        from azsfront.emulator_server import Bench
        path = Path(tempfile.mkdtemp()) / "st.json"
        b = Bench("pde", "COM99", [1], products={1: 1, 2: 2})
        b.state_file = str(path)
        b.emu.nozzles[1].transaction = 103
        b.emu.nozzles[1].totals[1] = Decimal("101031.61")
        b.save_state()
        b2 = Bench("pde", "COM99", [1], products={1: 1, 2: 2})
        b2.load_state(str(path))
        self.assertEqual(b2.emu.nozzles[1].transaction, 103)
        self.assertEqual(b2.emu.nozzles[1].totals[1], Decimal("101031.61"))


if __name__ == "__main__":
    unittest.main()
