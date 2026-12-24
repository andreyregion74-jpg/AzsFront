"""Обрыв питания, связи и падение программы: купюра не теряется и не удваивается."""

import random
import unittest
from collections import Counter

from azsfront.cashin import ccnet as cc
from azsfront.cashin.emul import RUBLES
from azsfront.cashin.journal import CREDITED, DISPUTED, STACKING
from tests.cashin_helpers import Rig

RUNS = 1200


class Crash(BaseException):
    """Падение программы в произвольном месте (BaseException — его никто не перехватывает)."""


def balance(r: Rig) -> str:
    """Пусто — деньги сошлись; иначе — что не так."""
    rows = r.journal.bills(10_000)
    credited = Counter(int(b["amount"]) for b in rows if b["state"] == CREDITED)
    disputed = Counter(int(b["amount"]) for b in rows if b["state"] == DISPUTED)
    real = Counter(r.emu.cassette)
    if credited - real:
        return f"зачтено, но в кассете нет: {credited - real}"
    if real - credited - disputed:
        return f"в кассете, но в журнале нет: {real - credited - disputed}"
    if any(b["state"] == STACKING for b in rows):
        return "судьба купюры не выяснена"
    for s in r.journal._rows("SELECT * FROM cashin_sessions"):
        own = sum(b["amount"] for b in rows if b["session_id"] == s["id"] and b["state"] == CREDITED)
        if s["total"] != own:
            return f"сеанс {s['id']}: итог {s['total']}, купюр на {own}"
    return ""


class RestartTest(unittest.TestCase):
    """Каждая строка таблицы раздела 6: что ответил приёмник после перезапуска программы."""

    def stacking(self) -> Rig:
        r = Rig().ready()
        r.svc.start_session()
        r.run()
        r.emu.insert(500)
        self.assertTrue(r.run(3, lambda: r.states() == [(500, "stacking")]))
        return r

    def check(self, r, state):
        r.boot()
        r.ready()
        self.assertEqual(r.states(), [(500, state)])
        self.assertEqual(balance(r), "")
        self.assertEqual(r.journal.session(1)["state"], "interrupted")

    def test_moving_then_stacked(self):
        self.check(self.stacking(), "credited")

    def test_stacked_event_waits(self):
        r = self.stacking()
        r.t += 5
        self.check(r, "credited")

    def test_crash_before_stack_command(self):
        r = self.stacking()
        r.emu.state, r.emu.until = cc.ESCROW, r.t + 5           # команда не дошла: купюра ещё на удержании
        self.check(r, "returned")
        self.assertEqual(r.emu.returned, [500])

    def test_returned_event_waits(self):
        r = self.stacking()
        r.emu.state = cc.RETURNING
        r.t += 5
        self.check(r, "returned")

    def test_power_loss_in_validator(self):
        r = self.stacking()
        r.emu.state = cc.ESCROW
        r.emu.command("power off")
        r.emu.command("power on")
        self.check(r, "returned")

    def test_power_loss_in_stacker(self):
        r = self.stacking()
        r.emu.command("power off")
        r.emu.command("power on")
        self.check(r, "disputed")
        self.assertEqual(r.emu.cassette, [500])

    def test_acceptor_forgot(self):
        r = self.stacking()
        r.t += 5
        r.emu.event = None
        r.emu._tick()
        r.emu.event = None                                      # событие пропало, приёмник просто ждёт
        self.check(r, "disputed")

    def test_repeat_after_restart_not_doubled(self):
        """Программа записала купюру, но упала, не подтвердив событие: приёмник назовёт её ещё раз."""
        r = self.stacking()
        r.run(3)
        self.assertEqual(r.states(), [(500, "credited")])
        r.emu.event = (cc.STACKED, 4)
        self.check(r, "credited")

    def test_acceptor_absent_after_restart(self):
        r = self.stacking()
        r.emu.command("cut")
        r.boot()
        r.run(60)
        self.assertEqual(r.states(), [(500, "disputed")])


class RandomTest(unittest.TestCase):
    def one(self, seed: int) -> str:
        rnd = random.Random(seed)
        r = Rig()
        amounts = [m * 10 ** p for m, p in RUBLES.values()]
        crash_in = [None]

        def line(raw):
            """Линия, на которой программа может «упасть» до или после обмена."""
            if crash_in[0] is not None:
                crash_in[0] -= 1
                if crash_in[0] == 0:
                    crash_in[0] = None
                    if rnd.random() < 0.5:
                        r.emu.handle(raw)
                    raise Crash
            return r.emu.handle(raw)

        r.boot(line)
        for _ in range(rnd.randint(40, 120)):
            x = rnd.random()
            try:
                if x < 0.30:
                    r.emu.insert(rnd.choice(amounts))
                elif x < 0.40:
                    if not r.svc.busy and r.svc.ready:
                        r.svc.start_session(rnd.choice([None, 1000, 3000]))
                elif x < 0.43:
                    r.svc.finish_session()
                elif x < 0.48:
                    r.emu.lose = rnd.randint(1, 7)
                elif x < 0.50:
                    r.emu.lose_acks = rnd.randint(1, 20)
                elif x < 0.53:
                    r.emu.command(rnd.choice(["cut", "link", "link"]))
                elif x < 0.57:
                    r.emu.stacker_keeps = rnd.random() < 0.5
                    r.emu.command("power off")
                    r.t += rnd.random() * 3
                    r.emu.command("power on")
                elif x < 0.60:
                    r.emu.command(rnd.choice(["jam", "cassette out", "clear", "clear"]))
                elif x < 0.65:
                    crash_in[0] = rnd.randint(1, 12)
                r.run(rnd.choice([0.2, 0.4, 1.0, 3.0]))
            except Crash:
                r.t += rnd.random() * 8
                r.boot(line)
        crash_in[0] = None
        r.emu.lose = r.emu.lose_acks = 0
        r.emu.command("link")
        r.emu.command("clear")
        r.svc.finish_session()
        r.run(80)
        if not r.svc.ready or r.svc.busy:
            return f"не вернулся к работе: {r.svc.status()}"
        self.seen["credited"] += sum(s == CREDITED for _, s in r.states())
        self.seen["disputed"] += sum(s == DISPUTED for _, s in r.states())
        return balance(r)

    def test_money_always_balances(self):
        self.seen = Counter()
        for seed in range(RUNS):
            problem = self.one(seed)
            if problem:
                self.fail(f"зерно {seed}: {problem}")
        self.assertGreater(self.seen["credited"], RUNS)         # прогоны действительно двигали деньги
        self.assertGreater(self.seen["disputed"], 0)


if __name__ == "__main__":
    unittest.main()
