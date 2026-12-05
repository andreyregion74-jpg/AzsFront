"""Драйвер PDE в программе: продажа через Station на имитаторе колонки PDE."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station  # noqa: E402
from azsfront.emulator import PdeEmulator  # noqa: E402
from azsfront.protocols import pde  # noqa: E402
from azsfront.protocols.common import LineSettings, PresetKind, Rejected, State  # noqa: E402
from azsfront.transport import LoopTransport  # noqa: E402

_journals: list = []


def tearDownModule():
    while _journals:
        _journals.pop().close()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(extra: dict | None = None, decimals: int = 2):
    clock = Clock()
    line = {"name": "PDE", "protocol": "pde", "port": "emulator", "baudrate": 9600, "bytesize": 7, "parity": "E",
            "stopbits": 2, "timeout": 0.1, "currency_decimals": decimals, "emulator_flow": "1.0",
            "pde_accept_wait": 0.2, **(extra or {}),
            "nozzles": [{"addr": 11, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "58.90"},
                        {"addr": 12, "pump": 1, "number": 2, "fuel": "АИ-95", "price": "65.10"},
                        {"addr": 21, "pump": 2, "number": 1, "fuel": "АИ-92", "price": "58.90"}]}
    cfg = {"lines": [line], "workstation": {"start_mode": "auto"}, "close_confirm": "never"}
    j = Journal(":memory:")
    _journals.append(j)
    st = Station(cfg, j, clock=clock)
    events = []
    st.on_event = lambda kind, data: events.append((kind, data))
    for ln in st.lines:
        ln.open()
    st.poll_once()
    return st, clock, events


def run(st, clock, seconds, step=0.5):
    t = 0.0
    while t < seconds:
        clock.t += step
        st.poll_once()
        t += step


def fills(events):
    return [d[1] for k, d in events if k == "fill"]


class Sale(unittest.TestCase):
    def test_takes_control_on_start(self):
        st, _, _ = make()
        emu = st.lines[0].emulator.emu
        self.assertEqual(emu.nozzles[1].log[:1], ["C1"])            # при включении драйвера
        self.assertEqual(st.find(1, 1).status.state, State.IDLE)

    def test_volume_sale(self):
        st, clock, events = make()
        nz = st.find(1, 2)
        emu = st.lines[0].emulator
        emu.lift(12)
        st.poll_once()
        self.assertEqual(nz.status.state, State.CALLING)
        self.assertEqual(st.find(1, 1).status.state, State.IDLE)    # другой рукав той же стороны
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        side = emu.emu.nozzles[1]
        self.assertEqual(side.log[-1], "A0001000065102")             # код топлива = номер рукава (P24 по умолчанию)
        run(st, clock, 3)
        self.assertEqual(nz.status.state, State.FUELING)
        run(st, clock, 10)
        f = fills(events)
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0]["volume"], f[0]["amount"]), ("10.00", "651.00"))
        self.assertIn("D,S,C2,C5,C6", ",".join(side.log))          # закрытие
        self.assertEqual(f[0]["counter_end"], "102010.00")
        self.assertIsNone(nz.order)

    def test_money_sale_rounds_down(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        st.lines[0].emulator.lift(11)
        st.poll_once()
        st.preset(nz, PresetKind.MONEY, Decimal("1000"))
        self.assertEqual(st.lines[0].emulator.emu.nozzles[1].dose, Decimal("16.97"))   # 1000 / 58,90 = 16,978
        run(st, clock, 20)
        f = fills(events)
        self.assertEqual((f[0]["volume"], f[0]["amount"]), ("16.97", "999.53"))

    def test_underfill_waits_operator(self):
        st, clock, events = make()
        st.payments = {"наличные": {"close_confirm": "underfill"}}
        nz = st.find(1, 1)
        emu = st.lines[0].emulator
        emu.lift(11)
        st.poll_once()
        st.preset(nz, PresetKind.VOLUME, Decimal("20"))
        run(st, clock, 5)
        emu.hang(11)
        run(st, clock, 2)
        self.assertEqual(nz.status.state, State.FINISHED)
        self.assertIn("underfill", [k for k, _ in events])
        self.assertEqual(fills(events), [])
        with self.assertRaises(Rejected):                            # долива в PDE нет
            st.resume(nz)
        st.finish(nz)
        self.assertEqual(fills(events)[0]["volume"], "5.00")

    def test_wrong_fuel_code(self):
        st, _, _ = make({"pde_fuel_codes": {"11": 3}})               # в колонке код 3, а программа шлёт 1
        st.lines[0].driver.codes = {11: 1}
        nz = st.find(1, 1)
        with self.assertRaises(Rejected) as e:
            st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        self.assertIn("P24", str(e.exception))
        self.assertIsNone(nz.order)

    def test_fuel_code_setting(self):
        st, _, _ = make({"pde_fuel_codes": {"11": 2, "12": 1}})
        st.lines[0].emulator.lift(11)
        st.poll_once()
        st.preset(st.find(1, 1), PresetKind.VOLUME, Decimal("5"))
        self.assertEqual(st.lines[0].emulator.emu.nozzles[1].log[-1], "A0000500058902")

    def test_cancel_before_fuel(self):
        st, _, _ = make()
        nz = st.find(2, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        st.cancel(nz)
        st.poll_once()
        self.assertEqual(nz.status.state, State.IDLE)
        self.assertIn("C0,C1", ",".join(st.lines[0].emulator.emu.nozzles[2].log))

    def test_price_over_100(self):
        st, _, _ = make(decimals=2)
        nz = st.find(1, 1)
        nz.price = Decimal("180.10")
        with self.assertRaises(Rejected) as e:
            st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        self.assertIn("1 знак", str(e.exception))
        st2, _, _ = make(decimals=1)
        nz2 = st2.find(1, 1)
        nz2.price = Decimal("180.10")
        st2.preset(nz2, PresetKind.VOLUME, Decimal("5"))
        self.assertEqual(st2.lines[0].emulator.emu.nozzles[1].log[-1], "A0000500018011")   # кадр 17.10

    def test_extended_protocol(self):
        st, clock, events = make({"pde_extended": True}, decimals=1)
        nz = st.find(1, 1)
        nz.price = Decimal("180.10")
        st.lines[0].emulator.lift(11)
        st.poll_once()
        st.preset(nz, PresetKind.VOLUME, Decimal("1000"))
        self.assertEqual(st.lines[0].emulator.emu.nozzles[1].log[-1], "A00010000000018011")   # кадр 17.10
        run(st, clock, 3)
        st.lines[0].emulator.hang(11)
        run(st, clock, 2)
        self.assertEqual(fills(events)[0]["price"], "180.1")


class Driver(unittest.TestCase):
    """Драйвер напрямую на имитаторе: стоп, суммарник, сбой контрольной суммы."""

    def make(self):
        self.t = 0.0
        self.emu = PdeEmulator([1], products={1: 1, 2: 2}, clock=lambda: self.t)
        tr = LoopTransport(self.emu.handle)
        self.drv = pde.Pde(tr, LineSettings(protocol="pde", timeout=0.05, extra={"pde_accept_wait": 0.2}))

    def test_totals(self):
        self.make()
        self.assertEqual(self.drv.totals(12).volume, Decimal("102000.00"))

    def test_stop_then_finish_unblocks(self):
        self.make()
        self.emu.lift(1, 1)
        self.drv.poll(11)
        self.drv.preset(11, PresetKind.VOLUME, Decimal("10"), Decimal("58.90"))
        self.t += 3
        self.assertEqual(self.drv.poll(11).state, State.FUELING)
        self.drv.stop(11)
        self.t += 3
        st = self.drv.poll(11)
        self.assertEqual(st.state, State.FINISHED)
        res = self.drv.finish(11)
        self.assertEqual(res.volume, Decimal("2.40"))                # 0,8 л/с × 3 с
        self.assertEqual(self.emu.nozzles[1].state, "2")             # закрыто и разблокировано, кран снят

    def test_bad_checksum_naks(self):
        self.make()
        self.emu.lift(1, 2)
        orig = self.emu.handle
        calls = {"n": 0}

        def broken(frame):
            ans = orig(frame)
            if len(ans) > 4 and calls["n"] == 0:
                calls["n"] += 1
                return ans[:-1] + bytes([ans[-1] ^ 1])
            return ans
        self.drv.t.handler = broken
        st = self.drv.poll(12)
        self.assertEqual(st.state, State.CALLING)                    # после NAK колонка повторила кадр


class NewFormat(unittest.TestCase):
    """Новый формат: у линии PDE адрес задан один на ТРК (сторона), рукав = номер пистолета."""

    def test_two_pumps_by_side(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_stationcfg import pde_cfg
        cfg = pde_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 2}])
        cfg["lines"][0].update(pde_accept_wait=0.2, emulator_flow="1.0")
        cfg["workstation"] = {"start_mode": "auto"}
        j = Journal(":memory:")
        _journals.append(j)
        st = Station(cfg, j, clock=Clock())
        for ln in st.lines:
            ln.open()
        st.poll_once()
        self.assertEqual([(n.addr, n.pump, n.number) for n in st.nozzles],
                         [(11, 1, 1), (12, 1, 2), (21, 2, 1), (22, 2, 2)])
        self.assertTrue(all(n.status.state == State.IDLE for n in st.nozzles))  # обе ТРК отвечают
        emu = st.lines[0].emulator
        self.assertEqual(sorted(emu.emu.nozzles), [1, 2])           # стороны имитатора — адреса ТРК
        emu.lift(21)
        st.poll_once()
        self.assertEqual(st.find(2, 1).status.state, State.CALLING)
        self.assertEqual(st.find(1, 1).status.state, State.IDLE)
        st.preset(st.find(2, 1), PresetKind.VOLUME, Decimal("5"))
        self.assertIsNotNone(st.find(2, 1).order)                  # доза ушла на сторону 2


class Defence(unittest.TestCase):
    """Станция не собирает два рукава с одним адресом на линии и не роняет опрос на кривом адресе."""

    def station(self, nozzles):
        line = {"name": "PDE", "protocol": "pde", "port": "emulator", "baudrate": 9600, "bytesize": 7, "parity": "E",
                "stopbits": 2, "timeout": 0.1, "currency_decimals": 2, "pde_accept_wait": 0.2,
                "nozzles": [{"addr": a, "pump": p, "number": n, "fuel": "АИ-92", "price": "58.90"}
                            for a, p, n in nozzles]}
        j = Journal(":memory:")
        _journals.append(j)
        st = Station({"lines": [line], "workstation": {"start_mode": "auto"}}, j, clock=Clock())
        for ln in st.lines:
            ln.open()
        return st

    def test_duplicate_address_skipped_with_error(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_stationcfg import pde_cfg
        from azsfront.messages import MessageBoard, check_station
        from datetime import datetime
        j = Journal(":memory:")
        _journals.append(j)
        st = Station(pde_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 1}]), j, clock=Clock())
        self.assertEqual([(n.pump, n.addr) for n in st.nozzles], [(1, 11), (1, 12)])
        self.assertTrue(st.config_errors)
        self.assertTrue(all(p == 2 and "ТРК 2" in t for p, t in st.config_errors), st.config_errors)
        board = MessageBoard()
        check_station(board, st, datetime.now(), 0.0, 10)
        warn = [m for m in board.active(0) if m.key.startswith("config:")]
        self.assertTrue(warn and all(m.level.value == "yellow" and m.pump == 2 for m in warn), warn)

    def test_bad_address_does_not_break_poll(self):
        st = self.station([(1, 1, 1), (11, 2, 1)])          # адрес 1 — не «сторона×10 + рукав»
        st.poll_once()
        self.assertEqual(st.find(1, 1).status.state, State.OFFLINE)
        self.assertIn("11, 12, 21", st.find(1, 1).status.error)
        self.assertEqual(st.find(2, 1).status.state, State.IDLE)


class Settings(unittest.TestCase):
    def test_codes_and_validate(self):
        from azsfront.stationcfg import parse_codes, price_warnings
        self.assertEqual(parse_codes("11=2; 12=1"), {"11": 2, "12": 1})
        with self.assertRaises(ValueError):
            parse_codes("11:2")
        cfg = {"lines": [{"name": "P", "protocol": "pde", "currency_decimals": 2, "nozzles": [
            {"addr": 1, "pump": 1, "number": 1, "price": "65.10"},
            {"addr": 12, "pump": 1, "number": 2, "price": "180.10"}]}]}
        w = " ".join(price_warnings(cfg))
        self.assertNotIn("сторона×10", w)                          # адрес ТРК — как на колонке, без подсказок
        self.assertIn("1 знак", w)

    def test_example_config_loads(self):
        import json
        from azsfront.controller import Station
        cfg = json.loads((Path(__file__).resolve().parents[1] / "config.example.json").read_text(encoding="utf-8"))
        for ln in cfg["lines"]:
            ln["port"] = "emulator"
        j = Journal(":memory:")
        _journals.append(j)
        st = Station(cfg, j)
        drv = st.lines[2].driver
        self.assertEqual((drv.name, drv.codes), ("PDE (Tatsuno)", {51: 2, 52: 1}))


if __name__ == "__main__":
    unittest.main()
