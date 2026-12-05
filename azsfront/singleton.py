"""Одна копия программы на станцию: именованный мьютекс Windows, имя — от пути к папке станции (`config.json`, `data`).
Две копии с одной базой и одними портами недопустимы; копии из разных папок друг другу не мешают."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

ERROR_ALREADY_EXISTS = 183
MESSAGE = ("Программа AzsFront уже запущена.\n\nЗакройте её или переключитесь на её окно — "
           "вторую копию запустить нельзя.")


def mutex_name(root: Path) -> str:
    key = os.path.normcase(str(Path(root).resolve()))
    return "Global\\AzsFront-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


class InstanceLock:
    """`acquire()` — True, если эта копия первая. Замок держится, пока жив процесс (или до `release()`)."""

    def __init__(self, root: Path):
        self.name = mutex_name(root)
        self._handle = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        handle = kernel.CreateMutexW(None, False, self.name)
        if not handle:
            return True                     # замок недоступен (редкость) — работу не блокируем
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is not None:
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32")
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(self._handle)
            self._handle = None


def warn_already_running() -> None:
    if os.environ.get("AZSFRONT_NO_DIALOG"):
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, MESSAGE, "AzsFront", 0x30)
    except Exception:  # noqa: BLE001
        print(MESSAGE)
