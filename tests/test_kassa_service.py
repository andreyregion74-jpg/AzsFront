import threading
import time
import unittest

from azsfront.kassa.emul import EmulKassa
from azsfront.kassa.model import KassaError
from azsfront.kassa.service import KassaService


class Stub(EmulKassa):
    """Эмулятор, который считает одновременные вызовы и умеет «зависать» до события."""

    def __init__(self):
        super().__init__()
        self.active = 0
        self.max_active = 0
        self.closed = 0
        self.open_fails = 0
        self.lock = threading.Lock()

    def open(self):
        if self.open_fails:
            self.open_fails -= 1
            raise KassaError("offline")
        super().open()

    def close(self):
        self.closed += 1

    def call(self, fn):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            return fn()
        finally:
            with self.lock:
                self.active -= 1


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.k = Stub()
        self.events = []
        self.svc = None

    def tearDown(self):
        if self.svc is not None:
            self.svc.stop()

    def start(self, **kw) -> KassaService:
        self.svc = KassaService(self.k, **kw)
        self.svc.on_event = lambda kind, data: self.events.append((kind, data))
        self.svc.start()
        return self.svc

    def test_jobs_in_order(self):
        svc = self.start()
        got = []
        for i in range(3):
            svc.submit(f"j{i}", lambda k, i=i: i, done=lambda res, err: got.append((res, err)))
        self.assertTrue(svc.wait_idle())
        self.assertEqual(got, [(0, None), (1, None), (2, None)])
        self.assertIn(("done", ("j2", 2)), self.events)

    def test_one_command_at_a_time(self):
        svc = self.start(timeout=0.3)
        release = threading.Event()
        got = []
        svc.submit("slow", lambda k: k.call(lambda: release.wait(10)), done=lambda r, e: got.append(e))
        svc.submit("next", lambda k: k.call(lambda: "ok"), done=lambda r, e: got.append(r))
        deadline = time.monotonic() + 5                 # ждём ответ таймаутом, а не 0,4 с по часам
        while not got and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        self.assertEqual(len(got), 1)                  # «slow» отвечен таймаутом, «next» ждёт (не дольше таймаута)
        self.assertEqual(got[0].code, "timeout")
        self.assertTrue(svc.busy)
        release.set()
        self.assertTrue(svc.wait_idle())
        self.assertEqual(got[1], "ok")
        self.assertEqual(self.k.max_active, 1)
        self.assertIn("error", [k for k, _ in self.events])

    def test_status_polling(self):
        self.start(status_every=0.05)
        deadline = time.monotonic() + 2
        while not any(k == "status" for k, _ in self.events) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(any(k == "status" for k, _ in self.events))
        self.assertIsNotNone(self.svc.last_status)
        self.assertTrue(self.svc.last_status.online)

    def test_open_failure_then_recover(self):
        self.k.open_fails = 1
        svc = self.start(status_every=0.05)
        deadline = time.monotonic() + 2
        while not any(k == "status" for k, _ in self.events) and time.monotonic() < deadline:
            time.sleep(0.01)
        kinds = [k for k, _ in self.events]
        self.assertEqual(kinds[0], "offline")
        self.assertIn("status", kinds)
        self.assertTrue(svc.wait_idle())

    def test_refresh_after_offline(self):
        self.k.fail_mode("offline")
        svc = self.start()
        svc.refresh()
        self.assertTrue(svc.wait_idle())
        self.assertEqual(self.events[-1][0], "offline")
        self.assertFalse(svc.last_status.online)
        self.k.fail_mode(None)
        svc.refresh()
        self.assertTrue(svc.wait_idle())
        self.assertEqual(self.events[-1][0], "status")

    def test_stop_closes_driver(self):
        svc = self.start()
        svc.submit("x", lambda k: 1)
        self.assertTrue(svc.wait_idle())
        svc.stop()
        svc.stop()
        self.assertEqual(self.k.closed, 1)
        self.svc = None

    def test_foreign_exception_wrapped(self):
        svc = self.start()
        got = []
        svc.submit("bad", lambda k: 1 / 0, done=lambda r, e: got.append(e))
        self.assertTrue(svc.wait_idle())
        self.assertEqual(got[0].code, "offline")
        self.assertIn("division", got[0].text)

    # ревью 1, 2, 6: зависший драйвер не блокирует навсегда, опоздавший результат доходит, stop() ждёт драйвер

    def test_hung_driver_does_not_block_forever(self):
        svc = self.start(timeout=0.1)
        release = threading.Event()
        got = []
        svc.submit("hung", lambda k: k.call(lambda: release.wait(5)), done=lambda r, e: got.append(e))
        svc.submit("next", lambda k: k.call(lambda: "ok"), done=lambda r, e: got.append(e))
        self.assertTrue(svc.wait_idle(2))
        self.assertEqual([e.code for e in got], ["timeout", "timeout"])
        self.assertEqual(got[1].text, "Касса занята предыдущей командой")
        self.assertEqual(self.k.max_active, 1)
        release.set()

    def test_late_result_delivered(self):
        svc = self.start(timeout=0.1)
        got, late = [], []
        svc.submit("slow", lambda k: (time.sleep(0.3), "ok")[1], done=lambda r, e: got.append(e),
                   late=lambda r, e: late.append((r, e)))
        deadline = time.monotonic() + 2
        while not late and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(got[0].code, "timeout")
        self.assertEqual(late, [("ok", None)])

    def test_submit_after_stop_errors(self):
        svc = self.start()
        svc.stop()
        self.svc = None
        got = []
        svc.submit("x", lambda k: 1, done=lambda r, e: got.append(e))
        self.assertEqual(got[0].code, "offline")
        self.assertFalse(svc.busy)

    def test_stop_waits_running_command_before_close(self):
        order = []
        real_close = self.k.close
        self.k.close = lambda: (order.append("close"), real_close())
        svc = self.start(timeout=0.1)
        svc.submit("slow", lambda k: (time.sleep(0.3), order.append("done"))[1])
        time.sleep(0.15)
        self.assertTrue(svc.stop())
        self.svc = None
        self.assertEqual(order, ["done", "close"])


if __name__ == "__main__":
    unittest.main()
