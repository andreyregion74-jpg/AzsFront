"""Имитатор АЗТ 2.0: долив в режиме confirm_first — сначала «8», потом «U» (стенд 19.10.2026)."""
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.emulator import Topaz20Emulator  # noqa: E402
from azsfront.protocols import topaz20 as tz  # noqa: E402

ACK, CAN = tz.encode_response(short=tz.ACK), tz.encode_response(short=tz.CAN)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class TopupAfterConfirm(unittest.TestCase):
    def sale_with_underfill(self, **kw):
        clock = Clock()
        emu = Topaz20Emulator([2], clock=clock, currency_decimals=1, **kw)
        n = emu.nozzles[2]
        req = lambda cmd, data="": emu.handle(tz.encode(2, cmd, data))  # noqa: E731
        emu.lift(2)
        for cmd, data in (("Q", "1801"), ("T", "01000"), ("2", ""), ("V", "")):
            self.assertEqual(req(cmd, data), ACK, cmd)
        clock.t += 5
        emu.hang(2)                                   # недолив: 10 л заказано
        req("5")
        self.assertEqual(req("8"), ACK)               # подтверждение сразу
        return emu, n, req, clock

    def test_default_rejects_u_after_8(self):
        emu, n, req, clock = self.sale_with_underfill()
        self.assertEqual(req("U"), CAN)

    def test_key_continues_previous_transaction(self):
        emu, n, req, clock = self.sale_with_underfill(topup_after_confirm=True)
        poured, tr = n.dispensed, n.transaction
        self.assertLess(poured, Decimal("10"))
        self.assertEqual(req("U"), ACK)
        self.assertEqual(req("2"), ACK)
        emu.lift(2)
        clock.t += 60
        emu.tick()
        self.assertEqual(n.state, "4")
        self.assertEqual(n.dispensed, Decimal("10"))  # долито до дозы той же транзакцией
        self.assertEqual(n.transaction, tr)

    def test_new_order_cancels_topup(self):
        emu, n, req, clock = self.sale_with_underfill(topup_after_confirm=True)
        self.assertEqual(req("Q", "1801"), ACK)
        self.assertEqual(req("U"), CAN)


if __name__ == "__main__":
    unittest.main()
