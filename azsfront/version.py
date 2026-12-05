"""Версия программы. Номер меняется вручную при выпуске (`tools/release.py --version`), сведения о сборке — из
`_build.py`, который создаёт скрипт выпуска (в git его нет; у запуска из исходников — «из исходников»)."""

from __future__ import annotations

VERSION = "0.1.8"


def build_info() -> dict:
    try:
        from . import _build
    except ImportError:
        return {}
    return {"date": getattr(_build, "DATE", ""), "commit": getattr(_build, "COMMIT", "")}


def full_version() -> str:
    """«0.1.0 (сборка 03.11.2026, ab12cd3)» или «0.1.0 (из исходников)»."""
    info = build_info()
    if not info:
        return f"{VERSION} (из исходников)"
    parts = [p for p in (f"сборка {info['date']}" if info.get("date") else "", info.get("commit", "")) if p]
    return f"{VERSION} ({', '.join(parts)})" if parts else VERSION
