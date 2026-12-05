"""Стенд-имитатор по TCP: наша СУ подключается как сторонняя программа; разбор потока и ловля битых пакетов."""

import socket
import sys
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station  # noqa: E402
from azsfront.emulator_server import Bench, FrameSplitter  # noqa: E402
from azsfront.protocols import iskra as isk  # noqa: E402
from azsfront.protocols import topaz20 as tz  # noqa: E402
from azsfront.protocols.common import PresetKind, State  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Splitter(unittest.TestCase):
    def test_topaz_stream(self):
        sp = FrameSplitter("topaz20")
        good = tz.encode(1, "1") + tz.encode(16, "Q", "6150")
        bad = bytearray(tz.encode(2, "1"))
        bad[-1] ^= 0x01
        res = sp.feed(good[:5]) + sp.feed(good[5:] + bytes(bad))      # пакет приходит кусками
        self.assertEqual([e for _, e in res][:2], ["", ""])
        self.assertIn("CS", res[2][1])

    def test_iskra_stream(self):
        sp = FrameSplitter("iskra")
        good = isk.Frame(1, "T").encode()
        bad = bytearray(isk.Frame(2, "T").encode())
        bad[-1] ^= 0x01
        res = sp.feed(b"\x00garbage" + good + bytes(bad))
        self.assertEqual(res[0][1], "")
        self.assertIn("CRC", res[1][1])


class OverTcp(unittest.TestCase):
    def run_sale(self, protocol, line_extra):
        port = free_port()
        logs = []
        bench = Bench(protocol, f"tcp://127.0.0.1:{port}", [1], flow="20", log=logs.append)
        th = threading.Thread(target=bench.run, daemon=True)
        th.start()
        time.sleep(0.3)
        cfg = {"workstation": {"start_mode": "auto"}, "lines": [{"name": "L", "protocol": protocol, "port": f"tcp://127.0.0.1:{port}", "timeout": 0.5,
                          **line_extra, "nozzles": [{"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92",
                                                     "price": "61.50"}]}]}
        st = Station(cfg, Journal(":memory:"))
        fills = []
        st.on_event = lambda k, d: fills.append(d[1]) if k == "fill" else None
        try:
            for line in st.lines:
                line.open()
            st.poll_once()
            nz = st.nozzles[0]
            self.assertEqual(nz.status.state, State.IDLE, logs[-5:])
            st.preset(nz, PresetKind.VOLUME, Decimal("10"))
            bench.emu.lift(1)
            for _ in range(40):
                time.sleep(0.05)
                st.poll_once()
                if fills:
                    break
                if nz.status.state == State.STOPPED or (nz.status.state == State.FINISHED):
                    bench.emu.hang(1)
            bench.emu.hang(1)
            for _ in range(10):
                st.poll_once()
                if fills:
                    break
            self.assertTrue(fills, logs[-10:])
            self.assertEqual(Decimal(fills[0]["volume"]), Decimal("10"))
            self.assertEqual(bench.stats["bad"], 0)
            self.assertGreater(bench.stats["ok"], 5)
        finally:
            st.stop()
            st.journal.close()
            bench.stop()
            th.join(2)

    def test_topaz_over_tcp(self):
        self.run_sale("topaz20", {})

    def test_iskra_over_tcp(self):
        self.run_sale("iskra", {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1})


if __name__ == "__main__":
    unittest.main()
