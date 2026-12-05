import unittest
from datetime import datetime
from decimal import Decimal as D

from azsfront.levels.alarms import evaluate
from azsfront.levels.base import LevelGauge, StubGauge, TankReading
from azsfront.levels.mathgauge import MathGauge
from azsfront.levels.service import GaugeService

CFG = {"number": 1, "fuel": "АИ-95", "capacity": 10000, "dead_mm": 0, "dead_l": 0, "water_alarm_mm": 50}


def rd(**kw):
    return TankReading(tank=1, at=datetime.now(), **kw)


class FakeGauge(LevelGauge):
    def __init__(self, queue, tanks=(1,), poll_s=10.0, name="Фейк"):
        self.name, self.poll_s, self.tanks = name, poll_s, list(tanks)
        self.queue, self.closed, self.reads = list(queue), False, 0

    def read(self):
        self.reads += 1
        item = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
        if isinstance(item, Exception):
            raise item
        return [item]

    def close(self):
        self.closed = True


def kinds(alarms):
    return sorted(a.kind for a in alarms)


class EvaluateTest(unittest.TestCase):
    def test_evaluate_water_overfill_empty(self):
        self.assertEqual(evaluate(rd(water_mm=D(49)), CFG, 95, "г"), [])
        a = evaluate(rd(water_mm=D(50)), CFG, 95, "г")
        self.assertEqual([(x.kind, x.text) for x in a], [("water", "Резервуар 1 АИ-95: вода 50 мм")])
        self.assertEqual(evaluate(rd(water_mm=D(500)), {**CFG, "water_alarm_mm": 0}, 95, "г"), [])
        a = evaluate(rd(volume_l=D(9600)), CFG, 95, "г")
        self.assertEqual([(x.kind, x.text) for x in a], [("overfill", "Резервуар 1 АИ-95: перелив")])
        self.assertEqual(evaluate(rd(volume_l=D(9500)), CFG, 95, "г"), [])
        a = evaluate(rd(volume_l=D(150)), {**CFG, "dead_l": 200}, 95, "г")
        self.assertEqual([(x.kind, x.text) for x in a], [("empty", "Резервуар 1 АИ-95: мёртвый остаток")])
        self.assertEqual(kinds(evaluate(rd(level_mm=D(30)), {**CFG, "dead_mm": 50}, 95, "г")), ["empty"])
        self.assertEqual(evaluate(rd(level_mm=D(30)), CFG, 95, "г"), [])

    def test_offline_only(self):
        a = evaluate(rd(ok=False, water_mm=D(99)), CFG, 95, "Струна")
        self.assertEqual([(x.kind, x.text) for x in a],
                         [("offline", "Резервуар 1 АИ-95: нет связи с уровнемером «Струна»")])


class ServiceTest(unittest.TestCase):
    def make(self, gauges, clock=None):
        svc = GaugeService(gauges, {"tanks": [CFG]}, **({"clock": clock} if clock else {}))
        self.events = []
        svc.on_event = lambda k, d: self.events.append((k, d))
        return svc

    def test_alarm_once_then_clear(self):
        g = FakeGauge([rd(water_mm=D(60)), rd(water_mm=D(70)), rd(water_mm=D(0))])
        svc = self.make([g])
        svc.poll_once(force=True)
        svc.poll_once(force=True)
        self.assertEqual([e[0] for e in self.events if e[0] == "alarm"], ["alarm"])
        self.assertEqual(kinds(svc.alarms()), ["water"])
        svc.poll_once(force=True)
        self.assertEqual([e[1] for e in self.events if e[0] == "alarm_clear"], [(1, "water")])
        self.assertEqual(svc.alarms(), [])
        self.assertEqual(sum(1 for e in self.events if e[0] == "reading"), 3)

    def test_driver_exception_offline(self):
        g = FakeGauge([RuntimeError("порт"), rd(level_mm=D(1000))])
        svc = self.make([g])
        svc.poll_once(force=True)
        r = svc.readings()[1]
        self.assertFalse(r.ok)
        self.assertIn("ошибка драйвера", r.text)
        self.assertEqual(kinds(svc.alarms()), ["offline"])
        svc.poll_once(force=True)
        self.assertTrue(svc.readings()[1].ok)
        self.assertEqual(svc.alarms(), [])

    def test_stop_closes_and_joins(self):
        g = FakeGauge([rd(level_mm=D(1))])
        svc = self.make([g])
        svc.start()
        th = svc._thread
        self.assertTrue(svc.stop())
        self.assertTrue(g.closed)
        self.assertFalse(th.is_alive())
        self.assertTrue(svc.stop())

    def test_tank_dropped_from_read_clears(self):
        g = FakeGauge([rd(water_mm=D(60)), None])
        g.read = lambda q=[[rd(water_mm=D(60))], []]: q.pop(0)
        svc = self.make([g])
        svc.poll_once(force=True)
        self.assertEqual(kinds(svc.alarms()), ["water"])
        svc.poll_once(force=True)
        self.assertEqual(svc.alarms(), [])
        self.assertEqual(svc.readings(), {})
        self.assertEqual([e[1] for e in self.events if e[0] == "alarm_clear"], [(1, "water")])

    def test_stopped_flag_blocks_open_and_read(self):
        g = FakeGauge([rd(level_mm=D(1))])
        svc = self.make([g])
        svc.stop()
        svc.poll_once(force=True)
        self.assertEqual(g.reads, 0)
        svc.start()                                     # новый запуск — новый флаг
        self.assertTrue(svc.stop())

    def test_refresh_polls_math_before_poll_s(self):
        t = [0.0]
        math = MathGauge.__new__(MathGauge)
        math.name, math.poll_s, math.tanks = "математический", 10.0, [1]
        reads = []
        math.read = lambda: reads.append(1) or [rd(level_mm=D(5))]
        stub = StubGauge("Струна", 10.0, [2])
        calls = []
        stub.read = lambda: calls.append(1) or []
        svc = self.make([math, stub], clock=lambda: t[0])
        svc.poll_once()                                 # первый опрос — все
        self.assertEqual((len(reads), len(calls)), (1, 1))
        t[0] = 1.0
        svc.poll_once()
        self.assertEqual((len(reads), len(calls)), (1, 1))
        svc.refresh()
        svc.poll_once()
        self.assertEqual((len(reads), len(calls)), (2, 1))


if __name__ == "__main__":
    unittest.main()
