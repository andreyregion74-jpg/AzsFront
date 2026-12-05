"""Сбор журнала для отправки разработчику: zip с журналами обмена, настройками без паролей и сведениями о программе.
Без Qt."""

from __future__ import annotations

import json
import platform
import sys
import zipfile
from datetime import datetime
from pathlib import Path

from . import exchlog
from .version import full_version


def program_info(config: dict, frozen: bool | None = None) -> str:
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    exe = Path(sys.executable)
    built = datetime.fromtimestamp(exe.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if frozen and exe.exists() else "—"
    lines = [f"Версия программы: {full_version()}",
             f"АЗС: {config.get('station', '')}",
             f"Сформировано: {datetime.now().isoformat(timespec='seconds')}",
             f"Сборка exe от: {built}" if frozen else "Запуск из исходников",
             f"Python: {sys.version.split()[0]} ({platform.architecture()[0]})",
             f"Система: {platform.platform()}"]
    kassa = config.get("kassa") or {}
    lines.append(f"Драйвер кассы: {kassa.get('driver') or 'нет'}")
    for line in config.get("lines") or []:
        lines.append(f"Линия: {line.get('name')} — {line.get('protocol')} {line.get('port')}")
    return "\n".join(lines) + "\n"


def collect(config: dict, log_dir: str | Path, out: str | Path, extra_files: list[Path] | None = None) -> Path:
    """Собрать zip: все файлы журнала из `log_dir`, `config.json` (секреты заменены на «***»), `о_программе.txt`."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("о_программе.txt", program_info(config))
        z.writestr("config.json", json.dumps(exchlog.mask(config), ensure_ascii=False, indent=2))
        logs = Path(log_dir)
        if logs.is_dir():
            for f in sorted(logs.glob(f"{exchlog.LOG_NAME}*")):
                z.write(f, f"logs/{f.name}")
        for f in extra_files or []:
            if f.is_file():
                z.write(f, f.name)
    return out
