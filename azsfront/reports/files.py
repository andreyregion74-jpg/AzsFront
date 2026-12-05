"""Папка отчётов и имена файлов. Без Qt."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..bases import shift_settings
from ..shift.model import Shift

_F = "%d_%m_%Y %H_%M"


def reports_dir(config: dict, config_path: Path) -> Path:
    """Папка отчётов из `shift.reports_dir`; относительная — от папки `config.json`."""
    folder = Path(shift_settings(config)["reports_dir"])
    return folder if folder.is_absolute() else Path(config_path).parent / folder


def stem(title: str, first: Shift, last: Shift, now: datetime) -> str:
    """Имя файла без расширения: `<Название> №N дд_мм_гггг чч_мм — дд_мм_гггг чч_мм` (период — `№N–M`).
    У открытой последней смены конец — `now`."""
    nums = f"№{first.number}" if first.number == last.number else f"№{first.number}–{last.number}"
    end = datetime.fromisoformat(last.closed_at) if last.closed_at else now
    return f"{title} {nums} {datetime.fromisoformat(first.opened_at).strftime(_F)} — {end.strftime(_F)}"
