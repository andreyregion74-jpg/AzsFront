"""Сокращение найденного сценария и заготовка теста.

`shrink` — дельта-отладка (ddmin): из списка шагов выкидываются куски (сначала половины, потом четверти … потом по
одному шагу), пока повтор по списку шагов (`monkey.replay`) всё ещё даёт ту же находку. Сначала — дешёвый проход по
«хвосту» (последние 25 / 60 / 150 шагов): нарушение чаще всего вызвано недавними шагами. Сокращение ограничено
по числу повторов (`SHRINK_MAX_TESTS`) и по времени (`SHRINK_SECONDS`): повтор длинного сценария стоит минуты.
Упёрлись в предел — результат правдивый, но не минимальный (`ShrinkResult.status == "limit"`)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from . import monkey
from .rules import Finding

SHRINK_MAX_TESTS = 60               # повторов сценария на сокращение
SHRINK_SECONDS = 180.0              # реальных секунд на сокращение
TAIL_WINDOWS = (25, 60, 150)        # сначала пробуем хвост сценария


def finding_key(f: Finding) -> tuple:
    """Подпись находки: правило + пост/пистолет (из подробностей) или последняя строка исключения (правило 1).
    Сокращённый сценарий должен давать ту же находку, а не любую другую того же правила."""
    d = f.details or {}
    row = d.get("row") or {}
    pump = d.get("pump", row.get("pump"))
    nozzle = d.get("nozzle", row.get("nozzle"))
    tail = None
    if f.rule == 1 and d.get("traceback"):
        tail = [ln for ln in str(d["traceback"]).splitlines() if ln.strip()][-1].strip()
    return (f.rule, pump, nozzle, tail)


def matches(key: tuple, f: Finding) -> bool:
    """`key` — подпись (`finding_key`) или номер правила (тогда совпадает любая находка этого правила)."""
    if isinstance(key, int):
        return f.rule == key
    got = finding_key(f)
    return all(want is None or want == have for want, have in zip(key, got))


def ddmin(steps: list[dict], fails: Callable[[list[dict]], bool], max_tests: int = SHRINK_MAX_TESTS,
          deadline: float | None = None) -> tuple[list[dict], bool]:
    """Подсписок `steps`, на котором `fails` истинно; порядок сохраняется. Возвращает (шаги, упёрлись_в_предел).
    Пока предел не достигнут, результат 1-минимален: ни один шаг убрать нельзя. Достигнут — это лучший найденный
    сценарий, не обязательно минимальный."""
    n, tests = 2, 0
    while len(steps) >= 2:
        if tests >= max_tests or (deadline is not None and time.monotonic() > deadline):
            return steps, True
        size = max(1, len(steps) // n)
        chunks = [steps[i:i + size] for i in range(0, len(steps), size)]
        reduced = False
        for i in range(len(chunks)):
            if tests >= max_tests or (deadline is not None and time.monotonic() > deadline):
                return steps, True
            rest = [st for j, c in enumerate(chunks) if j != i for st in c]       # без куска i
            tests += 1
            if rest and fails(rest):
                steps, n, reduced = rest, max(n - 1, 2), True
                break
        if not reduced:
            if n >= len(steps):
                break
            n = min(len(steps), n * 2)
    return steps, False


@dataclass
class ShrinkResult:
    steps: list[dict]
    status: str                     # "minimal" | "limit" | "not_reproduced" | "unchecked"
    tests: int = 0
    seconds: float = 0.0

    @property
    def note(self) -> str:
        if self.status == "not_reproduced":
            return "не воспроизводится повтором: находка зависит от того, что повтор по шагам не повторяет"
        if self.status == "unchecked":
            return (f"воспроизводимость не проверена: повтор {len(self.steps)} шагов не уложился в срок сокращения "
                    f"({self.seconds:.0f} с); увеличьте --shrink-seconds")
        if self.status == "limit":
            return f"сокращение остановлено по лимиту: {len(self.steps)} шагов, не минимальный сценарий"
        return ""


def shrink_ex(steps: list[dict], key, config: str = "demo", *, seed: int = 0, large: bool = False,
              dark: bool = False, actions: list | None = None, max_tests: int = SHRINK_MAX_TESTS,
              seconds: float = SHRINK_SECONDS) -> ShrinkResult:
    """Сократить сценарий, сохраняя находку `key` (подпись `finding_key` или номер правила)."""
    t0 = time.monotonic()
    deadline = t0 + seconds
    counter = [0]
    timed_out = [False]

    def fails(candidate: list[dict]) -> bool:
        counter[0] += 1
        r = monkey.replay(config, candidate, seed=seed, large=large, dark=dark, actions=actions, deadline=deadline)
        timed_out[0] = r.timed_out
        return not r.timed_out and any(matches(key, f) for f in r.findings)

    def done(status: str, out: list[dict]) -> ShrinkResult:
        return ShrinkResult(out, status, counter[0], time.monotonic() - t0)

    if not fails(steps):
        if timed_out[0]:                            # повтор оборван сроком: не знаем, воспроизводится ли
            return done("unchecked", steps)
        return done("not_reproduced", steps)        # повтор находку не воспроизводит — сокращать нечего
    for k in TAIL_WINDOWS:
        if k < len(steps) and counter[0] < max_tests and fails(steps[-k:]):
            steps = steps[-k:]
            break
    out, limit = ddmin(steps, fails, max(1, max_tests - counter[0]), deadline)
    return done("limit" if limit else "minimal", out)


def shrink(steps: list[dict], rule, config: str = "demo", *, seed: int = 0, large: bool = False,
           dark: bool = False, actions: list | None = None, max_tests: int = SHRINK_MAX_TESTS,
           seconds: float = SHRINK_SECONDS) -> list[dict]:
    """Шаги сокращённого сценария (`rule` — подпись находки или номер правила); подробности — `shrink_ex`."""
    return shrink_ex(steps, rule, config, seed=seed, large=large, dark=dark, actions=actions,
                     max_tests=max_tests, seconds=seconds).steps


def _slim(rec: dict) -> dict:
    return {"action": rec["action"], "draws": rec.get("draws", []), "advance": rec["advance"]}


def make_test(config: str, steps: list[dict], rule: int, *, seed: int = 0, large: bool = False, dark: bool = False,
              text: str = "", note: str = "", key: tuple | None = None) -> str:
    """Заготовка `unittest` из сценария: повторяет шаги и требует, чтобы такой находки не было. Пока ошибка в
    программе не исправлена, тест падает; после исправления — зелёный и остаётся в `tests/`. Текст находки и
    пометка («остановлено по лимиту») кладутся через `repr`: пути Windows с обратной косой чертой не ломают файл."""
    import pprint
    body = pprint.pformat([_slim(s) for s in steps], width=110, sort_dicts=False)
    key = key if key is not None else (rule, None, None, None)
    return f'''"""Находка «обезьяны-тестера»: правило {rule}, конфигурация {config}, seed {seed}.
Заготовка: перенесите в tests/ вместе с исправлением (шаги — данные, повтор не использует генератор случайных чисел)."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from azsfront.testing.monkey import replay
from azsfront.testing.shrink import matches

FINDING = {text!r}
NOTE = {note!r}                      # пусто — сценарий минимален; иначе сокращение остановлено по лимиту
KEY = {key!r}                        # подпись находки: правило, пост, пистолет, хвост исключения

STEPS = {body}


class MonkeyFinding(unittest.TestCase):
    def test_rule_{rule}_{config}_seed_{seed}(self):
        report = replay({config!r}, STEPS, seed={seed}, large={large}, dark={dark})
        found = [f.text for f in report.findings if matches(KEY, f)]
        self.assertEqual(found, [], FINDING)


if __name__ == "__main__":
    unittest.main()
'''
