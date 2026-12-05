"""Папка программы: у исходников — корень репозитория, у собранного exe — папка с exe (там config.json и data/);
у программы, поставленной через запускатель, — папка выше `versions/<версия>` (общая для всех версий)."""

import sys
from pathlib import Path


def station_root(exe: Path) -> Path:
    """Папка станции по пути к exe: `C:/AzsFront/versions/0.1.0/AzsFrontApp.exe` → `C:/AzsFront`; иначе папка exe."""
    folder = Path(exe).resolve().parent
    if folder.parent.name == "versions":
        return folder.parent.parent
    return folder


def launcher_root() -> Path:
    """Папка запускателя `AzsFront.exe` (рядом с ним — `versions`, `current.txt`)."""
    return Path(sys.executable).resolve().parent


ROOT = station_root(Path(sys.executable)) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
