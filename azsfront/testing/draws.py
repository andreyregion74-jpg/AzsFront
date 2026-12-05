"""Случайность тестера, записываемая как данные.

Весь выбор «обезьяны» идёт через один `StepRng`. В режиме записи он честно берёт числа из `random.Random(seed)` и
складывает их в журнал шага; в режиме повтора числа берутся из журнала (`begin(draws)`), а генератора нет вовсе.
Так шаг = (действие, числа выбора, секунды прогона часов) — данные, которые можно повторить и сокращать.

Повтор терпим к изменённому сценарию (после выкидывания шагов состояние другое): индекс выбора берётся по модулю
длины списка, число — в границах запроса; записи кончились — берётся «первый вариант» (индекс 0, нижняя граница,
`random() == 0.0`, то есть ответ «Да» на вопрос окна)."""

from __future__ import annotations

import random
import threading


class StepRng:
    def __init__(self, seed: int):
        self._seed, self._gen = seed, None
        self._lock = threading.RLock()          # вопросы окна (ответы «Да»/«Нет») могут прийти из любого потока
        self.replaying = False
        self.log: list = []
        self._queue: list = []

    @property
    def _r(self) -> random.Random:
        """Генератор создаётся при первой записи; повтор по списку шагов его не создаёт вовсе."""
        if self._gen is None:
            self._gen = random.Random(self._seed)
        return self._gen

    def begin(self, draws: list | None = None) -> None:
        """Начало шага: запись (draws=None) или повтор записанных чисел."""
        with self._lock:
            self.log = []
            self.replaying = draws is not None
            self._queue = list(draws) if draws is not None else []

    def _pop(self, default):
        return self._queue.pop(0) if self._queue else default

    def random(self) -> float:
        with self._lock:
            return self._random()

    def _random(self) -> float:
        if self.replaying:
            return min(max(float(self._pop(0.0)), 0.0), 0.999999)
        v = self._r.random()
        self.log.append(v)
        return v

    def randint(self, a: int, b: int) -> int:
        with self._lock:
            return self._randint(a, b)

    def _randint(self, a: int, b: int) -> int:
        if self.replaying:
            return min(max(int(self._pop(a)), a), b)
        v = self._r.randint(a, b)
        self.log.append(v)
        return v

    def randrange(self, n: int) -> int:
        return self.randint(0, n - 1)

    def _index(self, n: int) -> int:
        with self._lock:
            return self._index_locked(n)

    def _index_locked(self, n: int) -> int:
        if n <= 0:
            raise IndexError("пустой список выбора")
        if self.replaying:
            return int(self._pop(0)) % n
        i = self._r.randrange(n)
        self.log.append(i)
        return i

    def choice(self, seq):
        seq = list(seq)
        return seq[self._index(len(seq))]

    def choices(self, population, weights=None, k: int = 1):
        """Только k=1 (так выбирается действие шага); в повторе действие берётся по имени и сюда не попадает."""
        population = list(population)
        if self.replaying:
            return [population[self._index(len(population))]]
        i = self._r.choices(range(len(population)), weights=weights)[0]
        return [population[i]]
