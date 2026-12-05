"""Связь с 32-битным COM-драйвером ККТ через посредника `drvfr_bridge.ps1` в 32-битном PowerShell.

Python программы 64-битный, а `Addin.DrvFR` — 32-битный: напрямую он не подключается. Посредник живёт, пока включена
касса; обмен — строками JSON по stdin/stdout. Зависший или умерший посредник — `KassaError("offline")`, процесс
убивается, следующий вызов поднимает новый."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from .. import exchlog
from .model import KassaError

DEFAULT_POWERSHELL = os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                                  r"SysWOW64\WindowsPowerShell\v1.0\powershell.exe")
SCRIPT = str(Path(__file__).with_name("drvfr_bridge.ps1"))
START_TIMEOUT = 30.0            # PowerShell и COM-объект поднимаются несколько секунд


@dataclass
class BridgeReply:
    rc: object | None               # что вернул метод (код или WordBool); None — метод не вызывался
    result_code: int = 0            # ResultCode драйвера после метода
    result_text: str = ""           # ResultCodeDescription
    values: dict = field(default_factory=dict)
    error: str | None = None        # исключение COM (нет метода/свойства, неверный тип)


def _plain(value):
    return float(value) if isinstance(value, Decimal) else value


class ComBridge:
    def __init__(self, powershell: str | None = None, script: str | None = None, timeout: float = 20.0,
                 progid: str = "Addin.DrvFR"):
        self.powershell = powershell or DEFAULT_POWERSHELL
        self.script = script or SCRIPT
        self.timeout = timeout
        self.progid = progid
        self._proc: subprocess.Popen | None = None
        self._q: queue.Queue = queue.Queue()
        self._id = 0
        self._lock = threading.Lock()
        self.generation = 0             # растёт при каждом запуске посредника (новый, не подключённый объект драйвера)

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if self.alive:
            return
        self._kill()
        self._q = queue.Queue()
        try:
            self._proc = subprocess.Popen(
                [self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", self.script,
                 "-ProgId", self.progid],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            self._proc = None
            raise KassaError("offline", f"Не запускается посредник кассы: {e}") from e
        self.generation += 1
        threading.Thread(target=self._read, args=(self._proc, self._q), daemon=True, name="drvfr-bridge").start()
        ready = self._wait(lambda m: "ready" in m, max(self.timeout, START_TIMEOUT))
        if not ready.get("ready"):
            self._kill()
            raise KassaError("offline", f"Драйвер кассы не загрузился: {ready.get('error') or 'нет ответа'}")

    @staticmethod
    def _read(proc: subprocess.Popen, q: queue.Queue) -> None:
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8-sig", errors="replace").strip()
                if line.startswith("{"):
                    try:
                        q.put(json.loads(line))
                    except ValueError:
                        pass
        finally:
            q.put(None)                     # процесс закрыл вывод (вышел или умер)

    def _wait(self, match, timeout: float) -> dict:
        try:
            while True:
                msg = self._q.get(timeout=timeout)
                if msg is None:
                    self._kill()
                    raise KassaError("offline", "Посредник кассы завершился")
                if match(msg):
                    return msg
        except queue.Empty:
            self._kill()
            raise KassaError("offline", f"Касса не ответила за {timeout:g} с") from None

    def ensure(self) -> int:
        """Посредник запущен (если умер — запустить); вернуть его поколение."""
        with self._lock:
            if not self.alive:
                self.start()
            return self.generation

    def call(self, method: str | None = None, set: dict | None = None, get: Iterable[str] = ()) -> BridgeReply:
        with self._lock:
            if not self.alive:
                self.start()
            self._id += 1
            req = {"id": self._id, "set": {k: _plain(v) for k, v in (set or {}).items()}, "call": method,
                   "get": list(get)}
            exchlog.log("КАССА", "-> " + json.dumps({**req, "set": exchlog.mask(req["set"])}, ensure_ascii=False))
            try:
                self._proc.stdin.write((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
                self._proc.stdin.flush()
            except OSError as e:
                self._kill()
                raise KassaError("offline", "Посредник кассы не принимает команды") from e
            rid = self._id
            msg = self._wait(lambda m: m.get("id") == rid, self.timeout)
            values = msg.get("get") or {}
            exchlog.log("КАССА", "<- " + json.dumps(exchlog.mask(msg), ensure_ascii=False))
            return BridgeReply(msg.get("rc"), int(msg.get("result_code") or 0), str(msg.get("result_text") or ""),
                               values if isinstance(values, dict) else {}, msg.get("error"))

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass

    def stop(self) -> None:
        """Разорвать связь с ККТ и закрыть посредника (COM-порт свободен). Повтор безвреден."""
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            if proc.poll() is None:
                try:
                    proc.stdin.write(b'{"quit": true}\n')
                    proc.stdin.flush()
                    proc.wait(5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            self._kill()
