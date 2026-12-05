"""Резервные копии: журнал (SQLite) и `config.json` кладутся в папку `backup/<дата_время>` рядом с `config.json`.

Копия базы делается средствами SQLite (`Connection.backup`) — она целая, даже если программа в этот момент пишет.
Хранятся последние `keep` копий, старые удаляются. Без Qt."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

BACKUP_DIR = "backup"
DEFAULT_KEEP = 10
STAMP = "%Y-%m-%d_%H-%M-%S"


def make_backup(journal: sqlite3.Connection | None, config_path: str | Path, folder: str | Path,
                keep: int = DEFAULT_KEEP, reason: str = "", now: datetime | None = None) -> Path:
    """Создать копию; вернуть её папку. `journal` — открытое соединение (None — базы нет, копируется только конфиг).
    `reason` пишется в `причина.txt` («запуск», «закрытие смены», «по кнопке»). Лишние старые копии удаляются."""
    now = now or datetime.now()
    root = Path(folder)
    dest = root / now.strftime(STAMP)
    n = 1
    while dest.exists():                                    # две копии в одну секунду
        n += 1
        dest = root / f"{now.strftime(STAMP)}_{n}"
    dest.mkdir(parents=True)
    try:
        if journal is not None:
            out = sqlite3.connect(str(dest / "journal.sqlite3"))
            try:
                journal.backup(out)
            finally:
                out.close()
        cfg = Path(config_path)
        if cfg.is_file():
            shutil.copy2(cfg, dest / "config.json")
        if reason:
            (dest / "причина.txt").write_text(f"{reason}\n{now.isoformat(timespec='seconds')}\n", encoding="utf-8")
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)            # недоделанная копия хуже её отсутствия
        raise
    prune(root, keep)
    return dest


def backups(folder: str | Path) -> list[Path]:
    """Копии от старых к новым (имя папки — дата)."""
    root = Path(folder)
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


def prune(folder: str | Path, keep: int) -> None:
    items = backups(folder)
    for old in items[:max(0, len(items) - max(1, keep))]:
        shutil.rmtree(old, ignore_errors=True)
