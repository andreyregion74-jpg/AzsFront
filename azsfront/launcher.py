"""Запускатель программы (`AzsFront.exe`): запускает текущую версию из `versions/`, перезапускает её после обновления и
откатывается на прежнюю, если свежеустановленная версия не заработала. Только стандартная библиотека (exe маленький)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import updater

MAX_STARTS = 6                      # защита от бесконечной цепочки перезапусков и откатов
LOG_NAME = "launcher.log"


def _log(root: Path, text: str) -> None:
    try:
        folder = root / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / LOG_NAME, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}\n")
    except OSError:
        pass


def _message(title: str, text: str) -> None:
    """Окно с сообщением (запускатель без консоли): Windows MessageBox; иначе — в стандартный вывод."""
    if os.environ.get("AZSFRONT_NO_DIALOG"):            # автоматические проверки: без окна, только журнал запускателя
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
    except Exception:  # noqa: BLE001
        print(f"{title}: {text}")


def run(root: Path, args: list[str] | None = None, popen: Callable = subprocess.Popen,
        notify: Callable[[str, str], None] = _message) -> int:
    """Главный цикл. Возвращает код выхода для самого запускателя."""
    root = Path(root)
    args = list(args or [])
    for _ in range(MAX_STARTS):
        version = updater.current_version(root)
        exe = updater.version_dir(root, version) / updater.APP_EXE if version else None
        if exe is None or not exe.is_file():
            previous = updater.rollback(root)
            if previous is None:
                notify("AzsFront", "Не найдена установленная версия программы.\nПереустановите AzsFront.")
                _log(root, "версия не найдена, откатываться некуда")
                return 1
            _log(root, f"версия {version} не найдена — возврат на {previous}")
            notify("AzsFront", f"Версия {version} не найдена. Запускается прежняя: {previous}.")
            continue
        _log(root, f"запуск версии {version}")
        try:
            code = popen([str(exe), *args], cwd=str(root)).wait()
        except OSError as e:
            _log(root, f"версия {version} не запустилась: {e}")
            code = -1
        _log(root, f"версия {version} завершилась, код {code}")
        if code == updater.RESTART_CODE:
            continue                                        # после обновления программа просит запустить её снова
        if code != 0 and updater.pending_version(root) == version:
            previous = updater.rollback(root)               # свежая версия не успела «доказать» исправность
            if previous is not None:
                _log(root, f"откат с {version} на {previous}")
                notify("AzsFront", f"Новая версия {version} не заработала.\n"
                                   f"Восстановлена прежняя версия {previous}.")
                continue
        return 0 if code in (0, updater.RESTART_CODE) else code
    return 1


def main(argv: list[str] | None = None) -> None:
    from .appdir import launcher_root
    sys.exit(run(launcher_root(), list(sys.argv[1:] if argv is None else argv)))
