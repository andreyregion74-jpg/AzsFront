"""Личные настройки вида экрана оператора: тема и крупный шрифт. Файл `data/ui_prefs.json` (не в git)."""

from __future__ import annotations

import json
from pathlib import Path

from ..appdir import ROOT as APP_ROOT
from .theme import DEFAULT_THEME, THEMES

PREFS_PATH = APP_ROOT / "data" / "ui_prefs.json"
DEFAULTS = {"theme": DEFAULT_THEME, "large": False}


def load_prefs(path: Path | str = PREFS_PATH) -> dict:
    """Прочитать настройки; нет файла, битый JSON, чужие значения — значения по умолчанию."""
    out = dict(DEFAULTS)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if not isinstance(data, dict):
        return out
    if data.get("theme") in THEMES:
        out["theme"] = data["theme"]
    if isinstance(data.get("large"), bool):
        out["large"] = data["large"]
    return out


def save_prefs(prefs: dict, path: Path | str = PREFS_PATH) -> bool:
    """Записать настройки. Не получилось (папка недоступна) — False, работа не прерывается."""
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"theme": prefs.get("theme", DEFAULT_THEME), "large": bool(prefs.get("large"))},
                                ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except OSError:
        return False
