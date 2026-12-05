"""Снимки окна «Параметры системы»: раздел «Скидки», карточка скидки, карточка основания со скидками.

Запуск: python tools/ui_shots_discounts.py <папка для PNG>. Демо-конфигурация в памяти, config.json не читается
и не пишется, окно на экране не показывается."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import default_config  # noqa: E402
from azsfront.stationcfg import migrate  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402


def demo_config() -> dict:
    cfg = migrate(default_config())[0]
    cfg["discounts"] = [
        {"code": 1, "name": "Зелёные 80 к", "enabled": True,
         "steps": [{"fuel": "*", "from": "0", "kind": "rub", "value": "0.80"}]},
        {"code": 2, "name": "От 20 л", "enabled": True,
         "steps": [{"fuel": "АИ-92", "from": "20", "kind": "rub", "value": "1.00"},
                   {"fuel": "АИ-95", "from": "20", "kind": "pct", "value": "2"},
                   {"fuel": "ДТ", "from": "50", "kind": "fix", "value": "60,00"}]},
        {"code": 3, "name": "Акция выходного дня", "enabled": False, "steps": []},
    ]
    card = next(n for n, p in cfg["payments"].items() if not p.get("tech") and p.get("kind") == "cashless")
    cfg["payments"][card]["discounts"] = [2, 1]
    return cfg


def grab(widget, out: Path, name: str) -> None:
    QApplication.processEvents()
    path = out / f"ui_discounts_{name}.png"
    widget.grab().save(str(path))
    print(path)


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Укажите папку для снимков: python tools/ui_shots_discounts.py <папка>")
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    theme.apply_theme(app, "light", False)
    cfg = demo_config()
    tmp = Path(tempfile.mkdtemp(prefix="azsfront-shots-")) / "config.json"
    w = SettingsWindow(None, cfg, tmp)
    w.resize(1280, 800)
    w.setAttribute(Qt.WA_DontShowOnScreen, True)
    w.show()
    w.open_page("discounts")
    grab(w, out, "overview")
    w.open_page("discount:2")
    grab(w, out, "card")
    basis = next(n for n, p in w.cfg["payments"].items() if p.get("discounts"))
    w.open_page(f"payment:{basis}")
    w.pages["payments"].card.discount_list.setCurrentRow(0)
    grab(w, out, "basis")
    w.close()


if __name__ == "__main__":
    main()
