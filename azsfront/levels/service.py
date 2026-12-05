"""Служба уровнемеров: свой поток, опрос каждого уровнемера раз в `poll_s`, тревоги. Без Qt.

События (`on_event(kind, data)`) приходят из потока службы — окно переносит их в свой поток сигналом:
  ("reading", dict[int, TankReading]) — круг, где что-то опрошено; ("alarm", Alarm) — тревога появилась;
  ("alarm_clear", (резервуар, вид)) — тревога снята. Та же тревога повторно не шлётся."""

from __future__ import annotations

import threading
import time
import traceback
from datetime import datetime
from typing import Callable

from ..bases import ws_settings
from .alarms import Alarm, evaluate
from .base import LevelGauge, TankReading, make_gauges
from .mathgauge import MathGauge


class GaugeService:
    def __init__(self, gauges: list[LevelGauge], config: dict, clock: Callable[[], float] = time.monotonic):
        self.gauges = list(gauges)
        self.config = config
        self.clock = clock
        self.on_event: Callable[[str, object], None] = lambda kind, data: None
        self._lock = threading.RLock()
        self._readings: dict[int, TankReading] = {}
        self._alarms: dict[tuple[int, str], Alarm] = {}
        self._opened: dict[int, bool] = {}              # id(уровнемер) → открыт
        self._last: dict[int, float] = {}               # id(уровнемер) → время последнего опроса
        self._refresh = False
        self._stop = threading.Event()                  # у каждого запуска свой флаг
        self._thread: threading.Thread | None = None

    # ---------- управление ----------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), name="levels", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        """Остановить поток и закрыть все уровнемеры. Повтор безвреден. False — поток не завершился."""
        self._stop.set()
        th, self._thread = self._thread, None
        ok = True
        if th is not None:
            th.join(5)
            ok = not th.is_alive()
        with self._lock:
            for g in self.gauges:
                try:
                    g.close()
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                self._opened[id(g)] = False
        return ok

    def refresh(self) -> None:
        """Внеочередной опрос всех математических уровнемеров."""
        with self._lock:
            self._refresh = True

    def readings(self) -> dict[int, TankReading]:
        with self._lock:
            return dict(self._readings)

    def alarms(self) -> list[Alarm]:
        with self._lock:
            return list(self._alarms.values())

    # ---------- опрос ----------

    def _emit(self, kind: str, data) -> None:
        try:
            self.on_event(kind, data)
        except Exception:  # noqa: BLE001 — сбой подписчика не останавливает службу
            traceback.print_exc()

    def _run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self._round(stop, False)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            stop.wait(0.2)

    def poll_once(self, force: bool = False) -> None:
        """Один круг опроса в вызывающем потоке: force — все уровнемеры, иначе только подошедшие по времени."""
        self._round(self._stop, force)

    def _round(self, stop: threading.Event, force: bool) -> None:
        with self._lock:
            refresh, self._refresh = self._refresh, False
        now = self.clock()
        polled = False
        for g in self.gauges:
            if stop.is_set():                           # остановлена — драйверы не трогать
                return
            last = self._last.get(id(g))
            due = force or last is None or now - last >= g.poll_s or (refresh and isinstance(g, MathGauge))
            if not due:
                continue
            self._last[id(g)] = now
            self._poll_gauge(g, stop)
            polled = True
        if polled:
            self._emit("reading", self.readings())

    def _offline(self, g: LevelGauge, text: str) -> list[TankReading]:
        at = datetime.now()
        return [TankReading(tank=n, at=at, ok=False, text=text) for n in g.tanks]

    def _poll_gauge(self, g: LevelGauge, stop: threading.Event) -> None:
        try:
            if not self._opened.get(id(g)):
                if stop.is_set():
                    return
                g.open()
                self._opened[id(g)] = True
            if stop.is_set():
                return
            readings = g.read()
        except Exception as e:  # noqa: BLE001 — сбой драйвера = нет связи, служба жива
            traceback.print_exc()
            self._opened[id(g)] = False                 # переоткрыть на следующем опросе
            readings = self._offline(g, f"ошибка драйвера: {e}")
        cfg = {int(t["number"]): t for t in self.config.get("tanks") or []}
        fill_limit = ws_settings(self.config)["fill_limit"]
        events: list[tuple[str, object]] = []
        with self._lock:
            got = {r.tank for r in readings}
            for n in g.tanks:                           # резервуар выпал из ответа — показание и тревоги снять
                if n not in got:
                    self._readings.pop(n, None)
                    for k in [k for k in self._alarms if k[0] == n]:
                        del self._alarms[k]
                        events.append(("alarm_clear", k))
            for r in readings:
                self._readings[r.tank] = r
                found = evaluate(r, cfg.get(r.tank, {}), fill_limit, g.name)
                kinds = {a.kind for a in found}
                for a in found:
                    if (a.tank, a.kind) not in self._alarms:
                        events.append(("alarm", a))
                    self._alarms[(a.tank, a.kind)] = a
                for k in [k for k in self._alarms if k[0] == r.tank and k[1] not in kinds]:
                    del self._alarms[k]
                    events.append(("alarm_clear", k))
        for kind, data in events:
            self._emit(kind, data)


def make_gauge_service(config: dict, journal, tj, tech_names: set[str]) -> GaugeService:
    return GaugeService(make_gauges(config, journal, tj, tech_names), config)
