"""Уровнемер Veeder-Root TLS: кадр i201, контрольная сумма, единицы, опрос через имитатор, сборка из config.json."""

import sys
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from azsfront.levels.base import make_gauges  # noqa: E402
from azsfront.levels.service import GaugeService  # noqa: E402
from azsfront.levels.veeder_root import (ETX, SOH, ST_DELIVERY, ST_INVALID_HEIGHT, TankData,  # noqa: E402
                                         VeederRootEmulator, VeederRootError, VeederRootGauge, build_i201,
                                         checksum, command, parse_i201, to_reading)
from azsfront.transport import LoopTransport  # noqa: E402

# резервуар 1, продукт «1», состояние 0, 7 полей: 1000 л, 900 л, 500 л, 1234,5 мм, 10 мм, 15,25 °C, 20 л
TANK1 = "011000007" + "447A0000" + "44610000" + "43FA0000" + "449A5000" + "41200000" + "41740000" + "41A00000"


def frame(data: str, head: str = "i20100") -> bytes:
    """Кадр консоли, собранный вручную: сумма такая, что вместе с сообщением даёт 0 (16 бит)."""
    msg = SOH + (head + data).encode("ascii") + b"&&"
    cs = (0x10000 - (sum(msg) & 0xFFFF)) & 0xFFFF
    return msg + f"{cs:04X}".encode("ascii") + ETX


class FrameTest(unittest.TestCase):
    def test_command(self):
        self.assertEqual(command("i201"), b"\x01i20100")
        self.assertEqual(command("i201", 3), b"\x01i20103")

    def test_checksum_sums_to_zero(self):
        msg = b"\x01i201002412061530&&"
        self.assertEqual((sum(msg) + int(checksum(msg), 16)) & 0xFFFF, 0)

    def test_parse_hand_made_frame(self):
        at, tanks = parse_i201(frame("2412061530" + TANK1))
        self.assertEqual(at, datetime(2024, 12, 6, 15, 30))
        self.assertEqual(len(tanks), 1)
        t = tanks[0]
        self.assertEqual((t.tank, t.product, t.status), (1, "1", 0))
        self.assertEqual(t.values, {"volume": 1000.0, "tc_volume": 900.0, "ullage": 500.0, "height": 1234.5,
                                    "water": 10.0, "temperature": 15.25, "water_volume": 20.0})

    def test_parse_two_tanks_and_no_tanks(self):
        second = "02200040" + "3" + "447A0000" * 3       # 3 поля — короче обычного, разбираем по NN
        _, tanks = parse_i201(frame("2412061530" + TANK1 + second))
        self.assertEqual([t.tank for t in tanks], [1, 2])
        self.assertEqual(tanks[1].status, 0x0004)
        self.assertEqual(set(tanks[1].values), {"volume", "tc_volume", "ullage"})
        self.assertEqual(parse_i201(frame("2412061530"))[1], [])

    def test_build_and_parse_round_trip(self):
        t = TankData(4, "2", ST_DELIVERY, {"volume": 5000.5, "tc_volume": 4990.0, "ullage": 15000.0,
                                           "height": 987.25, "water": 0.0, "temperature": -3.5, "water_volume": 0.0})
        _, tanks = parse_i201(build_i201([t], datetime(2026, 12, 6, 8, 5)))
        self.assertEqual(tanks[0], t)

    def test_rejects_bad_frames(self):
        good = frame("2412061530" + TANK1)
        bad_sum = good[:-2] + (b"0" if good[-2:-1] != b"0" else b"1") + ETX
        cases = {
            "сумма": bad_sum,
            "без ETX": good[:-1],
            "без суммы": SOH + b"i201002412061530" + ETX,
            "не та команда": frame("2412061530", head="i20200"),
            "обрезан блок": frame("2412061530" + TANK1[:20]),
            "мусор в числе": frame("2412061530" + TANK1[:9] + "ZZZZZZZZ" + TANK1[17:]),
            "не поддерживает": SOH + b"9999FF1B" + ETX,
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(VeederRootError):
                parse_i201(data)


class ReadingTest(unittest.TestCase):
    AT = datetime(2026, 12, 6, 12, 0)

    def test_metric(self):
        _, (t,) = parse_i201(frame("2412061530" + TANK1))
        r = to_reading(t, 7, self.AT)
        self.assertEqual((r.tank, r.ok, r.text), (7, True, ""))
        self.assertEqual((r.volume_l, r.level_mm, r.water_mm, r.water_l, r.temperature),
                         (D("1000.0"), D("1234.5"), D("10.0"), D("20.0"), D("15.25")))

    def test_us_units_converted(self):
        t = TankData(1, "1", 0, {"volume": 100.0, "height": 10.0, "water": 1.0, "temperature": 50.0,
                                 "water_volume": 2.0})
        r = to_reading(t, 1, self.AT, "us")
        self.assertEqual((r.volume_l, r.level_mm, r.water_mm, r.water_l, r.temperature),
                         (D("378.5"), D("254.0"), D("25.4"), D("7.6"), D("10.00")))

    def test_status_notes(self):
        r = to_reading(TankData(1, "1", ST_DELIVERY | ST_INVALID_HEIGHT, {"volume": 1.0}), 1, self.AT)
        self.assertIn("приём топлива", r.text)
        self.assertIn("уровень вне допустимого", r.text)
        self.assertIsNone(r.level_mm)


class GaugeTest(unittest.TestCase):
    CFG = {"name": "TLS", "type": "veeder_root", "port": "emulator", "poll_s": 5, "timeout": 0.3,
           "tanks": [{"tank": 1, "probe": 3}, {"tank": 2, "probe": 4}]}

    def test_reads_through_emulator_and_maps_probe_to_tank(self):
        emu = VeederRootEmulator([3, 4])
        g = VeederRootGauge(self.CFG, LoopTransport(emu.handle))
        g.open()
        readings = {r.tank: r for r in g.read()}
        self.assertEqual(emu.requests, [b"\x01i20100"])
        self.assertEqual(set(readings), {1, 2})
        self.assertTrue(all(r.ok for r in readings.values()))
        self.assertGreater(readings[1].volume_l, readings[2].volume_l)
        self.assertEqual(g.tanks, [1, 2])
        self.assertEqual(g.poll_s, 5.0)

    def test_tank_missing_in_console(self):
        g = VeederRootGauge(self.CFG, LoopTransport(VeederRootEmulator([3]).handle))
        readings = {r.tank: r for r in g.read()}
        self.assertTrue(readings[1].ok)
        self.assertFalse(readings[2].ok)
        self.assertIn("не знает резервуар 4", readings[2].text)

    def test_no_answer_raises(self):
        g = VeederRootGauge(self.CFG, LoopTransport(lambda data: b""))
        with self.assertRaises(VeederRootError):
            g.read()

    def test_default_port_settings_and_own_emulator(self):
        g = VeederRootGauge({"type": "veeder_root", "port": "emulator", "tanks": [{"tank": 5}]})
        self.assertEqual((g.settings.baudrate, g.settings.bytesize, g.settings.parity, g.settings.stopbits),
                         (9600, 8, "N", 1))
        g.open()
        (r,) = g.read()
        self.assertEqual((r.tank, r.ok), (5, True))
        g.close()
        self.assertIsNone(g.transport)

    def test_make_gauges_and_service(self):
        config = {"tanks": [{"number": 1, "fuel": "АИ-92", "capacity": 20000},
                            {"number": 2, "fuel": "ДТ", "capacity": 20000}],
                  "levelgauges": [{**self.CFG, "tanks": [{"tank": 1, "probe": 1}, {"tank": 2, "probe": 2}]}]}
        gauges = make_gauges(config, None, None, set())
        self.assertEqual(len(gauges), 1)
        self.assertIsInstance(gauges[0], VeederRootGauge)
        svc = GaugeService(gauges, config)
        svc.poll_once(force=True)
        got = svc.readings()
        self.assertEqual(set(got), {1, 2})
        self.assertTrue(all(r.ok and r.volume_l > 0 for r in got.values()))
        svc.stop()


if __name__ == "__main__":
    unittest.main()
