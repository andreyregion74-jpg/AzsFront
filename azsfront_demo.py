"""Точка входа демо-программы (PyInstaller, `AzsFront-demo.exe`): всегда `--demo`, на имитаторах.

Настройки, журнал и вид экрана — во временной папке, она удаляется при выходе: рядом с exe ничего не появляется,
а рабочая программа на этом же ПК не затрагивается."""

import gc
import os
import runpy
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from azsfront import appdir


def close_databases() -> None:
    """Закрыть журнал: пока база открыта, Windows не даёт удалить её файл."""
    for item in gc.get_objects():
        if isinstance(item, sqlite3.Connection):
            try:
                item.close()
            except sqlite3.Error:
                pass


def main() -> None:
    folder = Path(tempfile.mkdtemp(prefix="AzsFront-demo-"))
    (folder / "data").mkdir()
    appdir.ROOT = folder                # до загрузки остальных модулей: они берут папку программы отсюда
    tempfile.tempdir = str(folder)
    if "--demo" not in sys.argv:
        sys.argv.append("--demo")
    try:
        runpy.run_module("azsfront", run_name="__main__", alter_sys=True)
    finally:
        close_databases()
        os.chdir(folder.parent)         # текущую папку Windows удалить не даёт
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
