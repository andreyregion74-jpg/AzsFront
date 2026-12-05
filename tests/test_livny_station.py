"""«Ливны» целиком: Station + имитатор КУП — продажа 15 л, обрыв налива, поток байт стенда."""

import sys
import unittest
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.emulator_server import FrameSplitter  # noqa: E402
from azsfront.protocols import livny as lv  # noqa: E402
from azsfront.protocols.common import PresetKind, State  # noqa: E402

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


def make():
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": "auto"}
    cfg["lines"] = [{"name": "Ливенка", "protocol": "livny", "port": "emulator", "baudrate": 4800, "bytesize": 8,
                     "parity": "N", "stopbits": 1, "timeout": 0.3, "emulator_flow": "1.5",
                     "nozzles": [{"addr": 4, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "58.90"},
                                 {"addr": 1, "pump": 1, "number": 2, "fuel": "АИ-95", "price": "61.10"},
                                 {"addr": 3, "pump": 2, "number": 1, "fuel": "АИ-92", "price": "54.90"}]}]
    j = Journal(":memory:")
    _journals.append(j)
    st = Station(cfg, j, clock=clock)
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


class LivnyStation(unittest.TestCase):
    def fills(self, events):
        return [d[1] for k, d in events if k == "fill"]

    def test_sale_15_liters(self):
        st, clock, events = make()
        nz = st.find(1, 1)                                   # адрес 4, АИ-92 58,90
        emu = nz.line.emulator
        self.assertEqual(nz.status.state, State.IDLE)
        st.preset(nz, PresetKind.VOLUME, Decimal("15"))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        emu.lift(nz.addr)
        run(st, clock, 4)
        self.assertEqual(nz.status.state, State.FUELING)
        run(st, clock, 15)
        emu.hang(nz.addr)
        run(st, clock, 2)
        fills = self.fills(events)
        self.assertEqual(len(fills), 1, nz.status)
        self.assertEqual((Decimal(fills[0]["volume"]), Decimal(fills[0]["amount"])),
                         (Decimal("15.00"), Decimal("883.50")))
        self.assertIsNone(nz.order)
        self.assertIn(nz.status.state, (State.IDLE, State.CALLING))

    def test_hang_before_dose_done_is_undershoot(self):
        st, clock, events = make()
        nz = st.find(2, 1)                                   # адрес 3, 54,90
        emu = nz.line.emulator
        st.preset(nz, PresetKind.VOLUME, Decimal("30"))
        emu.lift(nz.addr)
        run(st, clock, 8)
        emu.hang(nz.addr)
        run(st, clock, 1)
        self.assertEqual(nz.status.state, State.STOPPED)
        st.cancel(nz)
        fills = self.fills(events)
        self.assertEqual(len(fills), 1)
        vol = Decimal(fills[0]["volume"])
        self.assertTrue(0 < vol < 30, vol)
        self.assertEqual(Decimal(fills[0]["amount"]), (vol * Decimal("54.90")).quantize(Decimal("0.01"), ROUND_HALF_UP))

    def test_set_price(self):
        st, clock, events = make()
        nz = st.find(1, 2)                                   # адрес 1
        st.set_price(nz, Decimal("62.00"))
        self.assertEqual(nz.line.emulator.nozzles[1].price, Decimal("62.00"))
        st.poll_once()
        self.assertEqual(nz.status.price, Decimal("62.00"))

    def test_totals(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        self.assertEqual(st.totals(nz).volume, nz.line.emulator.nozzles[4].total_l)


class BenchSplitter(unittest.TestCase):
    def test_stream_split_and_errors(self):
        sp = FrameSplitter("livny")
        stream = lv.encode_request(4, "S") + lv.encode_request(4, "d", "01500") + lv.encode_request(4, "u")
        out = []
        for i in range(0, len(stream), 3):                   # кадры приходят кусками
            out += sp.feed(stream[i:i + 3])
        self.assertEqual([e for _, e in out], ["", "", ""])
        self.assertEqual(b"".join(r for r, _ in out), stream)
        bad = bytearray(lv.encode_request(2, "D"))
        bad[-2] ^= 0x10
        (raw, err), = sp.feed(bytes(bad))
        self.assertIn("контрольная сумма", err)


if __name__ == "__main__":
    unittest.main()
