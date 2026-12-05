"""Искра: доза задана на уже снятый кран — колонка ждёт «Пуск» (5): `1`/`D` -> сразу `5` (журнал 13.11.2026:
колонка стояла в состоянии 1 с поднятым краном 40 с, налив не начинался, команды `5` не было)."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.protocols.common import PresetKind, Rejected, State  # noqa: E402
try:                                             # discover tests (папка tests в пути) или python -m unittest tests.x
    from test_station import make, run  # noqa: E402
except ImportError:
    from tests.test_station import make, run  # noqa: E402


class StartOnLiftedNozzle(unittest.TestCase):
    PUMP = 3                                     # линия «Искра» из default_config

    def setUp(self):
        self.st, self.clock, self.events = make()
        self.nz = self.st.find(self.PUMP, 1)
        self.emu = self.nz.line.emulator
        self.addCleanup(self.st.stop)

    def test_money_order_on_lifted_nozzle_starts(self):
        self.emu.lift(self.nz.addr)
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.CALLING)
        self.st.preset(self.nz, PresetKind.MONEY, Decimal("1000"))
        run(self.st, self.clock, 3)
        self.assertEqual(self.nz.status.state, State.FUELING)
        self.assertGreater(self.nz.status.volume, 0)
        self.assertIn("5", self.emu.nozzles[self.nz.addr].log)       # «Пуск» ушёл в колонку

    def test_volume_order_on_lifted_nozzle_starts(self):
        self.emu.lift(self.nz.addr)
        self.st.poll_once()
        self.st.preset(self.nz, PresetKind.VOLUME, Decimal("10"))
        run(self.st, self.clock, 3)
        self.assertEqual(self.nz.status.state, State.FUELING)

    def test_order_before_lift_sends_no_start(self):
        """Кран снимают после заказа — колонка стартует сама, лишней команды «Пуск» нет."""
        self.st.preset(self.nz, PresetKind.VOLUME, Decimal("10"))
        self.st.poll_once()
        self.assertEqual(self.nz.status.state, State.AUTHORIZED)
        self.assertNotIn("5", self.emu.nozzles[self.nz.addr].log)
        self.emu.lift(self.nz.addr)
        run(self.st, self.clock, 3)
        self.assertEqual(self.nz.status.state, State.FUELING)
        self.assertNotIn("5", self.emu.nozzles[self.nz.addr].log)

    def test_start_refused_by_column_does_not_fail_order(self):
        """Колонка отказала на «Пуск» (02: уже сама стартовала, или не готова) — заказ всё равно принят."""
        self.emu.lift(self.nz.addr)
        self.st.poll_once()
        drv = self.nz.line.driver
        orig = drv.command

        def command(addr, cmd, what, **fields):
            if cmd == "5":
                raise Rejected("«пуск»: недопустимая команда в этом состоянии ТРК", "02")
            return orig(addr, cmd, what, **fields)

        drv.command = command
        order = self.st.preset(self.nz, PresetKind.MONEY, Decimal("500"))
        self.assertIsNotNone(order)
        self.assertIs(self.nz.order, order)


if __name__ == "__main__":
    unittest.main()
