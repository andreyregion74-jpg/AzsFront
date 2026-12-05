"""Блокировка резервуара в станции: пистолеты заблокированного резервуара не отпускают."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind, Rejected, State  # noqa: E402
from azsfront.ui.postmodel import tank_block_text  # noqa: E402
from tests.test_station import Clock, _journal, run, tearDownModule  # noqa: E402,F401


def make(start_mode="auto", cfg=None):
    clock = Clock()
    cfg = cfg or default_config()
    cfg["workstation"] = {"start_mode": start_mode}
    st = Station(cfg, _journal(), clock=clock)
    events = []
    st.on_event = lambda kind, data: events.append((kind, data))
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock, events


class StationTanks(unittest.TestCase):
    def test_nozzle_tank_explicit_and_by_fuel(self):
        st, _, _ = make()
        self.assertEqual(st.find(1, 1).tank, 1)          # АИ-92 — единственный резервуар марки
        self.assertEqual(st.find(3, 1).tank, 2)          # АИ-95
        cfg = default_config()
        cfg["tanks"].append({"number": 4, "fuel": "АИ-92", "capacity": 10000, "volume": 100})
        cfg["lines"][0]["nozzles"][0]["tank"] = 4
        st2, _, _ = make(cfg=cfg)
        self.assertEqual(st2.find(1, 1).tank, 4)         # явный
        self.assertIsNone(st2.find(2, 1).tank)           # две ёмкости АИ-92, не указана

    def test_preset_rejected_when_tank_blocked(self):
        st, _, _ = make()
        st.set_blocked_tanks({1})
        nz = st.find(1, 1)
        with self.assertRaises(Rejected) as cm:
            st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        self.assertIn("резервуар 1 заблокирован", str(cm.exception))
        self.assertIsNone(nz.order)
        st.set_blocked_tanks(set())
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))

    def test_bmu_and_resume_rejected(self):
        st, _, _ = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))   # удержан
        st.set_blocked_tanks({1})
        with self.assertRaises(Rejected):
            st.allow(nz)
        with self.assertRaises(Rejected):
            st.authorize_bmu(st.find(2, 1))               # тот же резервуар 1
        with self.assertRaises(Rejected):
            st.resume(nz)

    def test_running_fill_not_interrupted(self):
        st, clock, events = make()
        calls = []
        nz = st.find(1, 1)
        orig = nz.line.driver.stop
        nz.line.driver.stop = lambda *a, **k: (calls.append(a), orig(*a, **k))[1]
        st.preset(nz, PresetKind.VOLUME, Decimal("20"))
        st.poll_once()
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        self.assertEqual(nz.status.state, State.FUELING)
        st.set_blocked_tanks({1})
        run(st, clock, 20)
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 2)
        fills = [d for k, d in events if k == "fill"]
        self.assertEqual(len(fills), 1)
        self.assertEqual(Decimal(fills[0][1]["volume"]), Decimal("20"))
        self.assertEqual(calls, [])

    def test_other_tank_unaffected(self):
        st, _, _ = make()
        st.set_blocked_tanks({1})
        st.preset(st.find(3, 1), PresetKind.VOLUME, Decimal("10"))    # резервуар 2
        st.authorize_bmu(st.find(1, 2))                               # АИ-95, резервуар 2

    def test_tank_block_text(self):
        st, _, _ = make()
        nzs = st.nozzles
        self.assertEqual(tank_block_text(nzs, set()), "")
        self.assertEqual(tank_block_text([st.find(1, 1)], {1}), "пист. 1: резервуар 1 заблокирован")
        text = tank_block_text([st.find(1, 1), st.find(3, 1)], {1, 2})
        self.assertEqual(text, "пист. 1: резервуар 1 заблокирован · пист. 1: резервуар 2 заблокирован")
        self.assertEqual(tank_block_text([st.find(3, 1)], {1}), "")


if __name__ == "__main__":
    unittest.main()
