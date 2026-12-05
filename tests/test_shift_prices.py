"""Цены ГСМ (shift/prices.py) и запись конфига (stationcfg.write_config)."""

import json
import sys
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import NozzleStatus, PresetKind, State  # noqa: E402
from azsfront.shift.journal import ShiftJournal  # noqa: E402
from azsfront.shift.prices import CLOSED_ONLY, apply_prices, broadcast, plan_prices, sent_text  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from tests.test_station import run  # noqa: E402


def new_cfg() -> dict:
    cfg = migrate(default_config())[0]
    cfg["workstation"] = {"start_mode": "auto"}
    return cfg


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Prices(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "config.json"
        self.cfg = new_cfg()
        self.path.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
        self.journal = Journal(":memory:")
        self.sj = ShiftJournal(self.journal)
        self.stations = []

    def tearDown(self):
        for st in self.stations:
            st.stop()
        self.journal.close()
        self.tmp.cleanup()

    def station(self, cfg, clock=None):
        st = Station(runtime(cfg), self.journal, clock=clock or Clock())
        self.stations.append(st)
        for line in st.lines:
            line.open()
        st.poll_once()
        return st

    def test_plan(self):
        out, changes, errors = plan_prices(self.cfg, {"АИ-92": D("62"), "ДТ": D("74.90")})
        self.assertEqual(changes, ["АИ-92: 61,50 → 62,00"])
        self.assertEqual(errors, [])
        self.assertEqual(next(f for f in out["fuels"] if f["name"] == "АИ-92")["price"], "62.00")
        self.assertEqual(next(f for f in self.cfg["fuels"] if f["name"] == "АИ-92")["price"], "61.50")

    def test_closed_only(self):
        with self.assertRaisesRegex(ValueError, CLOSED_ONLY):
            apply_prices(self.sj, self.path, self.cfg, [("АИ-92", D("61.50"), D("62"))], "Иванов", True)
        self.assertEqual(self.sj.price_changes(), [])
        self.assertEqual(list(self.dir.glob("*.bak.json")), [])

    def test_writes_config_and_log(self):
        out, changes, _ = plan_prices(self.cfg, {"АИ-92": D("62")})
        ids = apply_prices(self.sj, self.path, out, [("АИ-92", D("61.50"), D("62.00"))], "Иванов", False)
        self.assertEqual(len(ids), 1)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(next(f for f in saved["fuels"] if f["name"] == "АИ-92")["price"], "62.00")
        baks = list(self.dir.glob("config.*.bak.json"))
        self.assertEqual(len(baks), 1)
        old = json.loads(baks[0].read_text(encoding="utf-8"))
        self.assertEqual(next(f for f in old["fuels"] if f["name"] == "АИ-92")["price"], "61.50")
        self.assertFalse((self.dir / "config.json.tmp").exists())
        row = self.sj.price_changes()[0]
        self.assertEqual((row["fuel"], row["old_price"], row["new_price"], row["by"]),
                         ("АИ-92", D("61.50"), D("62.00"), "Иванов"))
        self.assertEqual(row["sent"], {"ok": [], "failed": []})

    def test_broadcast_offline(self):
        out, _, _ = plan_prices(self.cfg, {"АИ-92": D("62"), "АИ-95": D("70")})
        st = self.station(out)
        n1, n2 = st.find(1, 1), st.find(1, 2)
        n1.line.emulator.nozzles[n1.addr].price = D("61.50")      # в колонках пока старые цены
        n2.line.emulator.nozzles[n2.addr].price = D("69.50")
        n2.status = NozzleStatus(State.OFFLINE)
        ok, failed = broadcast(st, {"АИ-92", "АИ-95"})
        self.assertIn("ТРК 1 пист. 1", ok)
        self.assertIn("ТРК 1 пист. 2 (нет связи)", failed)
        self.assertEqual(n1.line.emulator.nozzles[n1.addr].price, D("62.00"))
        self.assertEqual(n2.line.emulator.nozzles[n2.addr].price, D("69.50"))        # не дошла
        self.assertIn("Не дошло: ТРК 1 пист. 2 (нет связи)", sent_text(ok, failed))
        self.assertIn("цена уйдёт с первым заказом", sent_text(ok, failed))
        self.assertEqual(sent_text(ok, []), "Цены разосланы на ТРК")

    def test_order_uses_new_price(self):
        out, _, _ = plan_prices(self.cfg, {"АИ-92": D("62")})
        clock = Clock()
        events = []
        st = self.station(out, clock)
        st.on_event = lambda kind, data: events.append((kind, data))
        nz = st.find(1, 1)
        self.assertEqual(nz.price, D("62.00"))
        st.preset(nz, PresetKind.VOLUME, D("10"))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 12)
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 2)
        fills = [d[1] for k, d in events if k == "fill"]
        self.assertEqual(len(fills), 1)
        self.assertEqual(D(fills[0]["amount"]), D("620.00"))

    def test_bad_price(self):
        out, changes, errors = plan_prices(self.cfg, {"АИ-92": D("0")})
        self.assertEqual(changes, [])
        self.assertTrue(errors)
        self.assertIn("больше нуля", errors[0])
        self.assertEqual(next(f for f in out["fuels"] if f["name"] == "АИ-92")["price"], "61.50")


    def test_price_more_than_two_decimals(self):
        """«61,545» не округляется молча — отказ, как у суммы денег."""
        out, changes, errors = plan_prices(self.cfg, {"АИ-92": D("61.545")})
        self.assertEqual(changes, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("больше нуля", errors[0])
        self.assertEqual(next(f for f in out["fuels"] if f["name"] == "АИ-92")["price"], "61.50")

    def test_huge_price(self):
        _, changes, errors = plan_prices(self.cfg, {"АИ-92": D("1e30")})
        self.assertEqual(changes, [])
        self.assertIn("больше нуля", errors[0])


if __name__ == "__main__":
    unittest.main()
