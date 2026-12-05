"""Служба кассы: свой поток, одна очередь команд, таймаут, опрос состояния. Без Qt.

В кассе всегда не больше одной команды: задание, не уложившееся в таймаут, отвечается `KassaError("timeout")`, но
следующее начинается только когда драйвер освободится; не освободился и за следующий таймаут — следующее задание
отвечается «Касса занята предыдущей командой», драйвер не трогается (окно не ждёт зависшую кассу вечно). Результат
опоздавшего задания приходит в его колбэк `late` (чек мог допечататься). События (`on_event(kind, data)`) приходят из потока
службы — окно переносит их в свой поток сигналом:
  ("status", KassaStatus) — опрос удался; ("offline", KassaError) — касса не отвечает (опрос или подключение);
  ("done", (имя, результат)) — задание выполнено; ("error", (имя, KassaError)) — задание не выполнено."""

from __future__ import annotations

import queue
import threading
import time
import traceback
from typing import Callable

from .. import exchlog
from .base import Kassa
from .model import KassaError, KassaStatus

_STATUS = "__status__"


def event_text(kind: str, data) -> str:
    """Событие службы кассы для журнала обмена: номер ФД, смена и номер чека — как у настоящей кассы."""
    try:
        if kind == "status":
            return f"состояние: {data.to_dict()}"
        if kind in ("done", "error") and isinstance(data, tuple) and len(data) == 2:
            name, res = data
            if kind == "done" and hasattr(res, "fd"):
                return f"{name}: готово ФД={res.fd} смена={res.shift} чек={res.number} ФП={res.fp} {res.at}"
            return f"{name}: {kind} {getattr(res, 'code', '')} {res}".strip()
        return f"{kind}: {data}"[:300]
    except Exception:  # noqa: BLE001
        return kind
BUSY_TEXT = "Касса занята предыдущей командой"


class KassaService:
    def __init__(self, kassa: Kassa, timeout: float = 20.0, status_every: float = 60.0):
        self.kassa = kassa
        self.timeout = timeout
        self.status_every = status_every
        self.on_event: Callable[[str, object], None] = lambda kind, data: None
        self.last_status: KassaStatus | None = None
        self.last_error: KassaError | None = None       # почему последний опрос не удался (для «Устройств»)
        self._q: queue.Queue = queue.Queue()
        self._pending = 0
        self._cond = threading.Condition()
        self._opened = False
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_poll = 0.0
        self._late: tuple | None = None                 # (поток, ответ, колбэк late) задания, не уложившегося в таймаут
        self._stopped = False

    # ---------- управление ----------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, name="kassa", daemon=True)
        self._thread.start()
        self.refresh()

    def stop(self) -> bool:
        """Дождаться текущего задания, закрыть драйвер (порт свободен), остановить поток. Повтор безвреден.
        False — драйвер так и не освободился (зависшая касса): поток ещё жив, порт может быть занят."""
        self._stopped = True
        th, self._thread = self._thread, None
        if th is None:
            return True
        self._running = False
        self._q.put(None)
        th.join(3 * self.timeout + 1)
        return not th.is_alive()

    @property
    def busy(self) -> bool:
        with self._cond:
            return self._pending > 0

    def wait_idle(self, timeout: float = 5.0) -> bool:
        end = time.monotonic() + timeout
        with self._cond:
            while self._pending > 0:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
        return True

    def submit(self, name: str, fn: Callable[[Kassa], object],
               done: Callable[[object | None, KassaError | None], None] | None = None,
               late: Callable[[object | None, KassaError | None], None] | None = None) -> None:
        """`late` — результат задания, ответившего таймаутом, когда драйвер всё же закончил."""
        if self._stopped:                               # остановленная служба команд не принимает
            if done is not None:
                done(None, KassaError("offline", "Служба кассы остановлена"))
            return
        with self._cond:
            self._pending += 1
        self._q.put((name, fn, done, late))

    def refresh(self) -> None:
        """Внеочередной опрос состояния."""
        with self._cond:
            self._pending += 1
        self._q.put(_STATUS)

    # ---------- поток ----------

    def _emit(self, kind: str, data) -> None:
        exchlog.log("КАССА", event_text(kind, data))
        try:
            self.on_event(kind, data)
        except Exception:  # noqa: BLE001 — сбой подписчика не останавливает кассу
            traceback.print_exc()

    def _run(self) -> None:
        try:
            while True:
                if self._late is not None and not self._late[0].is_alive():
                    self._wait_late(0)                  # опоздавшее задание закончилось — отдать результат
                wait = max(0.01, self.status_every - (time.monotonic() - self._last_poll))
                if self._late is not None:
                    wait = min(wait, 0.05)
                try:
                    item = self._q.get(timeout=wait)
                except queue.Empty:
                    if time.monotonic() - self._last_poll < self.status_every:
                        continue
                    with self._cond:
                        self._pending += 1
                    item = _STATUS
                if item is None:
                    break
                try:
                    if item == _STATUS:
                        self._poll()
                    else:
                        self._job(*item)
                finally:
                    with self._cond:
                        self._pending -= 1
                        self._cond.notify_all()
        finally:
            try:
                self._wait_late(2 * self.timeout)       # не закрывать драйвер посреди команды
                self.kassa.close()
            except Exception:  # noqa: BLE001
                traceback.print_exc()

    def _call(self, fn: Callable[[Kassa], object], late=None):
        """Выполнить в помощнике с таймаутом; вернуть результат или поднять KassaError."""
        box: dict = {}

        def work():
            try:
                if not self._opened:
                    self.kassa.open()
                    self._opened = True
                box["res"] = fn(self.kassa)
            except KassaError as e:
                box["err"] = e
            except Exception as e:  # noqa: BLE001 — чужое исключение драйвера = касса недоступна
                box["err"] = KassaError("offline", f"{type(e).__name__}: {e}")

        th = threading.Thread(target=work, name="kassa-call", daemon=True)
        th.start()
        th.join(self.timeout)
        if th.is_alive():
            self._late = (th, box, late)            # следующее задание дождётся его (не дольше таймаута)
            raise KassaError("timeout")
        if "err" in box:
            if box["err"].code in ("offline", "timeout"):
                self._opened = False                # переподключиться перед следующей командой
            raise box["err"]
        return box.get("res")

    def _wait_late(self, limit: float) -> bool:
        """Дождаться опоздавшего задания не дольше `limit`; False — драйвер всё ещё занят."""
        if self._late is None:
            return True
        th, box, late = self._late
        th.join(limit)
        if th.is_alive():
            return False
        self._late = None
        if late is not None:
            try:
                late(box.get("res"), box.get("err"))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        return True

    def _poll(self) -> None:
        self._last_poll = time.monotonic()
        try:
            if not self._wait_late(self.timeout):
                raise KassaError("timeout", BUSY_TEXT)
            st = self._call(lambda k: k.status())
        except KassaError as e:
            self.last_status, self.last_error = KassaStatus(False), e
            self._emit("offline", e)
            return
        self.last_status, self.last_error = st, None
        self._emit("status", st)

    def _job(self, name: str, fn, done, late=None) -> None:
        res, err = None, None
        try:
            if not self._wait_late(self.timeout):
                raise KassaError("timeout", BUSY_TEXT)
            res = self._call(fn, late)
        except KassaError as e:
            err = e
        if done is not None:
            try:
                done(res, err)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        self._emit("error" if err else "done", (name, err if err else res))
