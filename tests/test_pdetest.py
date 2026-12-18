"""Тестер PDE: поиск ТРК, состояние, доза, подбор кода топлива — на имитаторе колонки."""

import sys
import time
import unittest
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from azsfront.emulator import PdeEmulator  # noqa: E402
from azsfront.pdetest import core  # noqa: E402
from azsfront.pdetest.core import Tester, Worker  # noqa: E402
from azsfront.protocols import pde  # noqa: E402
from azsfront.protocols.common import LineSettings, Rejected  # noqa: E402
from azsfront.transport import LoopTransport  # noqa: E402


class Rig:
    def __init__(self, addrs=(3, 7), handler=None, **kw):
        self.now = 0.0
        self.emu = PdeEmulator(list(addrs), clock=lambda: self.now, flow=D(1), **kw)
        self.sent = []

        def handle(data):
            self.sent.append(data)
            return (handler or self.emu.handle)(data)

        self.t = Tester(LoopTransport(handle), LineSettings(protocol="pde", timeout=0.002, retries=2),
                        clock=lambda: self.now)
        self.events = []
        self.t.on_event = lambda kind, text: self.events.append((kind, text))

    def scan(self, a=1, b=12):
        self.t.start_scan(a, b)
        while self.t.scanning:
            self.t.tick()
        return self

    def run(self, seconds, step=0.5):
        for _ in range(int(seconds / step)):
            self.now += step
            self.t.tick()

    def text(self, kind=None):
        return "\n".join(t for k, t in self.events if kind in (None, k))


class ScanTest(unittest.TestCase):
    def test_finds_all_and_changes_nothing(self):
        r = Rig((3, 7, 12)).scan()
        self.assertEqual(list(r.t.pumps), [3, 7, 12])
        self.assertTrue(all(p.view().state == "ожидание" for p in r.t.pumps.values()))
        commands = {t for n in r.emu.nozzles.values() for t in n.log}
        self.assertEqual(commands, {"S", "D"})              # ни C0/C1, ни доз
        r.run(5)
        self.assertEqual({t for n in r.emu.nozzles.values() for t in n.log}, {"S", "D"})

    def test_range_is_respected_and_checked(self):
        self.assertEqual(list(Rig((3, 7)).scan(4, 8).t.pumps), [7])
        for a, b in ((0, 5), (5, 4), (1, 51)):
            with self.assertRaises(Rejected):
                Rig().t.start_scan(a, b)

    def test_empty_line_and_noise_give_hints(self):
        r = Rig(handler=lambda d: b"").scan(1, 3)
        self.assertIn("никто не ответил", r.text("error"))
        r = Rig(handler=lambda d: b"\xff\x00\x81").scan(1, 3)
        self.assertEqual(r.t.pumps, {})
        self.assertIn("неразборчивый ответ на адресах 1, 2, 3", r.text("error"))

    def test_echo_line(self):
        emu = PdeEmulator([5])
        r = Rig(handler=lambda d: d + emu.handle(d)).scan(1, 8)     # линия возвращает свой же запрос
        self.assertEqual(list(r.t.pumps), [5])

    def test_stop_scan(self):
        r = Rig()
        r.t.start_scan(1, 50)
        r.t.tick()
        r.t.stop_scan()
        self.assertFalse(r.t.scanning)
        self.assertIn("прерван", r.text())


class DoseTest(unittest.TestCase):
    def start(self, r, addr=3, liters="5", price="60", **kw):
        r.t.pumps[addr].start(D(liters), D(price), **kw)
        return r.t.pumps[addr]

    def doses(self, r, addr=3):
        return [t for t in r.emu.nozzles[addr].log if t[0] == "A"]

    def test_searches_code_and_fills(self):
        r = Rig(products={1: 7, 2: 4}).scan()
        r.emu.lift(3, 2)
        r.run(0.5)
        p = self.start(r)
        r.run(40)
        self.assertEqual([t[-1] for t in self.doses(r)], ["2", "1", "3", "4"])
        self.assertEqual(p.codes, {2: 4})
        self.assertIsNone(p.job)
        self.assertIn("налив окончен: 5.00 л из 5, сумма 300.00; по суммарнику 5.00 л", r.text("result"))
        self.assertEqual(r.emu.nozzles[3].state, "2")       # транзакция закрыта
        r.emu.nozzles[3].log.clear()
        self.start(r)                                       # найденный код запомнен
        r.run(10)
        self.assertEqual([t[-1] for t in self.doses(r)], ["4"])
        r.scan()                                            # и переживает новый поиск
        self.assertEqual(r.t.pumps[3].codes, {2: 4})

    def test_waits_for_nozzle(self):
        r = Rig(products={1: 1}).scan()
        p = self.start(r)
        r.run(5)
        self.assertEqual(self.doses(r), [])
        self.assertEqual(p.view().state, "снимите кран")
        r.emu.lift(3, 1)
        r.run(2)
        self.assertEqual(p.view().state, "налив")
        r.run(10)
        self.assertIsNone(p.job)

    def test_nozzle_wait_expires(self):
        r = Rig().scan()
        p = self.start(r)
        r.run(61)
        self.assertIsNone(p.job)
        r.emu.lift(3, 1)
        r.run(5)
        self.assertEqual(self.doses(r), [])

    def test_no_search_tries_one_code(self):
        r = Rig(products={1: 7}).scan()
        r.emu.lift(3, 1)
        r.run(0.5)
        p = self.start(r, search=False, code=5)
        r.run(10)
        self.assertEqual([t[-1] for t in self.doses(r)], ["5"])
        self.assertIsNone(p.job)
        self.assertIn("проверены коды: 5", r.text("error"))

    def test_all_codes_fail_then_dose_cleared(self):
        r = Rig(products={1: 1}, price_decimals=2).scan()
        r.emu.nozzles[3].hose = 1
        r.emu.products = {1: 99}
        r.emu.lift(3, 1)
        r.run(0.5)
        p = self.start(r)
        r.run(60)
        self.assertEqual(sorted(t[-1] for t in self.doses(r)), list("0123456789"))
        self.assertIsNone(p.job)
        self.assertEqual(r.emu.nozzles[3].log[-2:], ["C0", "C1"])

    def test_hang_during_search_cancels(self):
        r = Rig(products={1: 9}).scan()
        r.emu.lift(3, 1)
        r.run(0.5)
        p = self.start(r)
        r.run(4)
        n = len(self.doses(r))
        r.emu.hang(3)
        r.run(10)
        self.assertEqual(len(self.doses(r)), n)
        self.assertIsNone(p.job)

    def test_stop_during_search(self):
        r = Rig(products={1: 9}).scan()
        r.emu.lift(3, 1)
        r.run(0.5)
        p = self.start(r)
        r.run(4)
        n = len(self.doses(r))
        p.stop()
        r.run(10)
        self.assertEqual(len(self.doses(r)), n)
        self.assertIsNone(p.job)
        self.assertEqual(r.emu.nozzles[3].state, "2")

    def test_stop_all_interrupts_fueling(self):
        r = Rig(products={1: 1}).scan()
        for a in (3, 7):
            r.emu.lift(a, 1)
        r.run(0.5)
        for a in (3, 7):
            self.start(r, a, "50")
        r.run(3)
        self.assertTrue(all(r.emu.nozzles[a].state == "3" for a in (3, 7)))
        r.t.stop_all()
        self.assertTrue(all(r.emu.nozzles[a].state == "0" for a in (3, 7)))
        r.run(2)
        for a in (3, 7):
            self.assertIsNone(r.t.pumps[a].job)
            self.assertTrue(0 < r.emu.nozzles[a].dispensed < 5)
            self.assertIn(f"ТРК {a}: налив окончен: {r.emu.nozzles[a].dispensed} л из 50", r.text())

    def test_stop_before_flow_does_not_report_old_volume(self):
        r = Rig(products={1: 1}).scan()
        r.emu.lift(3, 1)
        r.run(0.5)
        self.start(r)
        r.run(10)
        r.emu.nozzles[3].flow = D(0)
        r.events.clear()
        p = self.start(r)
        r.run(1)
        p.stop()
        r.run(1)
        self.assertIsNone(p.job)
        self.assertNotIn("5.00 л", r.text())

    def test_release_leaves_no_dose(self):
        for wait in (0.5, 3):                               # во время подбора и во время налива
            r = Rig(products={1: 1 if wait == 3 else 9}).scan()
            r.emu.lift(3, 1)
            r.run(0.5)
            self.start(r, liters="50")
            r.run(wait)
            r.t.release()
            self.assertNotEqual(r.emu.nozzles[3].state, "3")
            self.assertIsNone(r.t.pumps[3].job)

    def test_extended_format_detected(self):
        r = Rig(products={1: 1}, extended=True).scan()
        self.assertTrue(r.t.pumps[3].view().extended)
        r.emu.lift(3, 1)
        r.run(0.5)
        self.start(r, price="180.10")
        r.run(10)
        self.assertEqual(self.doses(r), ["A00000050000180101"])
        self.assertIn("налив окончен: 5.00 л", r.text())

    def test_price_above_100_needs_one_decimal(self):
        r = Rig(products={1: 1}, price_decimals=1).scan()
        with self.assertRaises(Rejected):
            self.start(r, price="180.1")
        self.assertIsNone(r.t.pumps[3].job)
        r.emu.lift(3, 1)
        r.run(0.5)
        self.start(r, price="180.1", price_decimals=1)
        r.run(10)
        self.assertIn("сумма 900.50", r.text())

    def test_foreign_states_rejected(self):
        r = Rig(products={1: 1}).scan()
        p = r.t.pumps[3]
        for st in "034":
            r.emu._set_state(r.emu.nozzles[3], st)
            r.run(0.5)
            with self.subTest(st), self.assertRaises(Rejected):
                self.start(r)
        p.close_fill()
        self.assertEqual(r.emu.nozzles[3].state, "1")

    def test_lost_link_during_fueling_warns_and_recovers(self):
        link = {"ok": True}
        r = Rig(products={1: 1}, handler=lambda d: r.emu.handle(d) if link["ok"] else b"")
        r.scan()
        r.emu.lift(3, 1)
        r.run(0.5)
        p = self.start(r, liters="8")
        r.run(2)
        link["ok"] = False
        r.run(3)
        self.assertIn("Остановите колонку вручную", r.text("error"))
        self.assertEqual(p.view().state, "нет связи")
        link["ok"] = True
        r.run(15)
        self.assertIsNone(p.job)
        self.assertIn("налив окончен: 8.00 л", r.text())


class StatusTest(unittest.TestCase):
    """Колонки, которые на запрос статуса S отвечают не так, как имитатор."""

    def setUp(self):
        wait = getattr(core, "ANSWER_WAIT_S", None)
        core.ANSWER_WAIT_S = 0.4
        self.addCleanup(setattr, core, "ANSWER_WAIT_S", wait)

    def rig(self, on_s, **kw):
        """on_s(кадр, ответ имитатора) — ответ на команду S."""
        def handle(data):
            f = pde.decode(data)
            return on_s(data) if f.text == "S" else self.r.emu.handle(data)
        self.r = Rig((3,), handler=handle, **kw)
        return self.r

    def test_late_answer(self):
        ready = [0.0]

        def handle(data):
            f = pde.decode(data)
            if f.text:
                ready[0] = time.monotonic() + 0.15
            if f.ctrl == pde.ENQ and time.monotonic() < ready[0]:
                return pde.encode_ctrl(f.trk, pde.CAN)              # ответ ещё готовится
            return r.emu.handle(data)
        r = Rig((3,), handler=handle)
        r.scan(3, 3)
        self.assertEqual(r.t.pumps[3].view().state, "ожидание")
        self.assertEqual(r.text("error"), "")

    def test_answer_without_ack(self):
        r = self.rig(lambda d: pde.encode(3, "s1110")).scan(3, 3)
        self.assertEqual(r.t.pumps[3].view().state, "ожидание")
        self.assertEqual(r.text("error"), "")

    def test_no_status_is_not_lost_link(self):
        for name, answer in (("ACK и молчание", pde.encode_ctrl(3, pde.ACK)), ("NAK", pde.encode_ctrl(3, pde.NAK)),
                             ("тишина", b"")):
            with self.subTest(name):
                r = self.rig(lambda d, a=answer: a, products={1: 1}).scan(3, 3)
                p = r.t.pumps[3]
                r.run(2)
                self.assertTrue(p.view().online)
                self.assertIn("на связи", p.view().state)
                self.assertNotIn("C1", r.emu.nozzles[3].log)        # поиск сам управление не берёт
                r.emu.nozzles[3].nozzle_up, r.emu.nozzles[3].hose = True, 1     # кран снят, но колонка не сказала
                p.start(D(5), D(60))
                r.run(12)
                self.assertIsNone(p.job)
                self.assertIn("налив окончен: 5.00 л", r.text())

    def test_take_control_gives_status(self):
        p = self.rig(lambda d: pde.encode_ctrl(3, pde.ACK)).scan(3, 3).t.pumps[3]
        p.unblock()
        self.assertEqual(p.view().state, "ожидание")

    def test_pause_between_frames(self):
        r = Rig((3,))
        r.t.t.gap = 0.03
        begin = time.monotonic()
        for _ in range(4):
            r.t.t.write(pde.encode_ctrl(3, pde.ENQ))
        self.assertGreaterEqual(time.monotonic() - begin, 0.085)


class DeafToFastAck:
    """Колонка, которая не слышит ACK, пришедший раньше чем через need секунд, и повторяет то же сообщение."""

    def __init__(self, addr, need, queue=("e63",)):
        self.emu, self.need = PdeEmulator([addr], products={1: 1}, flow=D(1)), need
        self.n = self.emu.nozzles[addr]
        self.n.queue.extend(queue)
        self.wait, self.sent_at, self.repeats = b"", 0.0, 0

    def handle(self, data):
        f = pde.decode(data)
        if f.ctrl == pde.ACK:
            if time.monotonic() - self.sent_at >= self.need:
                self.wait = b""
            return b""
        if f.ctrl == pde.ENQ and self.wait:
            self.repeats += 1
            self.sent_at = time.monotonic()
            return self.wait
        out = self.emu.handle(data)
        if f.ctrl == pde.ENQ and pde.decode(out).text:
            self.wait, self.sent_at = out, time.monotonic()
        return out


class AckTest(unittest.TestCase):
    def rig(self, need):
        pump = DeafToFastAck(2, need)
        return pump, Rig((2,), handler=pump.handle).scan(2, 2)

    def test_status_after_stuck_error(self):
        for need in (0.0, 0.008, 0.03):
            with self.subTest(need):
                pump, r = self.rig(need)
                v = r.t.pumps[2].view()
                self.assertEqual((v.state, v.error), ("ожидание", ""))
                r.run(2)
                before = pump.repeats
                r.run(5)
                self.assertEqual(pump.repeats, before)          # задержка подобрана и больше не меняется
                self.assertNotIn("C1", pump.n.log)

    def test_never_acknowledged_is_explained_once(self):
        pump, r = self.rig(99)
        r.run(10)
        v = r.t.pumps[2].view()
        self.assertTrue(v.online)
        self.assertEqual(v.error, "63")
        self.assertEqual(r.text().count("не принимает подтверждения"), 1)

    def test_control_all(self):
        r = Rig((2, 5, 9)).scan()
        r.emu._set_state(r.emu.nozzles[2], "0")
        r.emu._set_state(r.emu.nozzles[9], "4")
        r.run(0.5)
        r.t.control_all()
        self.assertEqual([r.t.pumps[a].view().state for a in (2, 5, 9)], ["ожидание", "ожидание", "отпуск окончен"])
        self.assertNotIn("C1", r.emu.nozzles[9].log)            # незакрытый отпуск не трогаем


class LiveCountTest(unittest.TestCase):
    """Литры на экране должны расти во время налива, как бы колонка их ни сообщала."""

    def fill(self, no_zero=False, silent=False, addrs=(3,), old=None):
        """no_zero — нулевой d после дозы не приходит (вместо него цифры прошлого отпуска old);
        silent — сама d не шлёт, только по запросу D."""
        asked = set()

        def handle(data):
            f = pde.decode(data)
            n = r.emu.nozzles.get(f.trk)
            if n and f.ctrl == pde.ENQ:
                if silent:
                    n.last_d = r.emu._d(n)
                    if f.trk not in asked:
                        n.queue[:] = [m for m in n.queue if m[0] != "d"]
                    elif any(m[0] == "d" for m in n.queue):
                        asked.discard(f.trk)
                if no_zero:
                    n.queue[:] = [m for m in n.queue if m[0] != "d" or m[11:17] != "000000"]
            out = r.emu.handle(data)
            if n and f.text == "D":
                asked.add(f.trk)
            if n and f.text[:1] == "A" and old:
                n.queue.append(f"d1021{old}6000")
            return out
        r = Rig(addrs, handler=handle, products={1: 1})
        r.scan()
        r.emu.lift(3, 1)
        r.run(0.5)
        return r, r.t.pumps[3]

    def watch(self, r, p, liters="8"):
        p.start(D(liters), D("60"))
        seen = []
        for _ in range(40):
            r.run(0.5)
            if p.job and p.job.phase == "fueling":
                seen.append(p.view().volume)
        self.assertIsNone(p.job)
        self.assertIn(f"налив окончен: {D(liters):.2f} л", r.text())
        self.assertEqual(seen, sorted(seen))
        return seen

    def test_no_zero_message(self):
        self.assertGreater(len(set(self.watch(*self.fill(no_zero=True)))), 10)

    def test_pump_reports_only_on_request(self):
        self.assertGreater(len(set(self.watch(*self.fill(silent=True)))), 6)

    def test_both(self):
        self.assertGreater(len(set(self.watch(*self.fill(no_zero=True, silent=True)))), 6)

    def test_old_fill_is_not_shown_as_live(self):
        r, p = self.fill(no_zero=True, old="030000000500")
        self.watch(r, p, "5")
        seen = self.watch(r, p)                             # прошлый отпуск — 5 л, его цифры приходят после дозы
        self.assertLess(max(seen[:2]), D(3))
        self.assertGreater(len(set(seen)), 10)

    def test_fueling_pump_is_polled_first(self):
        r, p = self.fill(addrs=(1, 2, 3, 4, 5, 6, 10, 11))
        p.start(D(50), D(60))
        r.run(2)
        r.sent.clear()
        r.run(8)                                            # 16 шагов
        polled = [pde.decode(d).trk for d in r.sent]
        self.assertEqual(set(polled), {1, 2, 3, 4, 5, 6, 10, 11})   # остальных тоже не забываем
        self.assertLessEqual(max(polled.count(a) for a in (1, 2, 4, 5, 6, 10, 11)), 4)
        self.assertGreaterEqual(polled.count(3), 16)


class WorkerTest(unittest.TestCase):
    def test_thread_scans_and_stops(self):
        emu = PdeEmulator([2])
        t = Tester(LoopTransport(emu.handle), LineSettings(protocol="pde", timeout=0.002, retries=1))
        views, closed = [], []
        w = Worker(t, lambda v, done, total: views.append((v, done, total)), closed.append)
        w.post(lambda: t.start_scan(1, 5))
        w.start()
        end = time.monotonic() + 5
        while time.monotonic() < end and not (views and views[-1][0] and views[-1][1] == 5):
            time.sleep(0.01)
        w.quit()
        w.join(5)
        self.assertEqual([v.addr for v in views[-1][0]], [2])
        self.assertEqual(closed, [""])

    def test_urgent_drops_only_ordinary(self):
        w = Worker(None, None, None)
        out = []
        w.post(lambda: out.append("доза"))
        w.post(lambda: out.append("стоп1"), urgent=True)
        w.post(lambda: out.append("стоп2"), urgent=True)
        w._commands()
        self.assertEqual(out, ["стоп1", "стоп2"])


if __name__ == "__main__":
    unittest.main()
