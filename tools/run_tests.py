"""Запуск тестов по частям: `python tools/run_tests.py 1/4` — первая четверть модулей, без аргумента — все.

Части не пересекаются и вместе дают полный набор, поэтому их можно гонять одновременно в разных окнах."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"


def pick(part: str) -> list[Path]:
    """Модули части «номер/всего». Крупные файлы раздаются по кругу, чтобы части шли примерно поровну."""
    number, total = (int(x) for x in part.split("/"))
    if not 1 <= number <= total:
        raise ValueError(part)
    files = sorted(TESTS.glob("test_*.py"), key=lambda p: (-p.stat().st_size, p.name))
    return files[number - 1::total]


def main(argv: list[str]) -> int:
    try:
        files = pick(argv[0] if argv else "1/1")
    except ValueError:
        print("Часть задаётся как «номер/всего», например 1/4")
        return 2
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = unittest.TestSuite(loader.discover(str(TESTS), pattern=f.name) for f in files)
    print(f"Модулей: {len(files)}, тестов: {suite.countTestCases()}", flush=True)
    if not suite.countTestCases():
        return 1
    return 0 if unittest.TextTestRunner().run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
