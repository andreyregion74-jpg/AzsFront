"""Снимки задачи 2: «Управление» с открытой плиткой «Ещё» и окно «Основание» (реальная графика Windows).

Запуск: python tools/ui_shots_t2.py  ->  data/ui_t2_*.png. Демо-конфигурация, config.json не читается."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.basisdialog import BasisDialog  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from ui_shots_t1 import grab  # noqa: E402

OUT = ROOT / "data"
VARIANTS = [("light", "light", False, (1280, 1024)), ("light_large", "light", True, (1280, 1024)),
            ("dark_1920", "dark", False, (1920, 1080)), ("dark_large_1920", "dark", True, (1920, 1080))]


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    cfg = default_config()
    for tag, name, large, size in VARIANTS:
        theme.apply_theme(app, name, large)
        journal = Journal(":memory:")
        st = Station(cfg, journal)
        w = Workstation(st, cfg, journal)
        w.prefs_path = None
        w.resize(*size)
        w.panel.btn_more.click()
        w.tick()
        grab(w, OUT / f"ui_t2_{tag}_more.png")
        w.panel.tiles.btn_next.click() if w.panel.tiles.btn_next.isVisible() else None
        grab(w, OUT / f"ui_t2_{tag}_more_p2.png")
        b = BasisDialog(w, w.selected, w.bases, w.bases[0])
        grab(b, OUT / f"ui_t2_{tag}_basis.png")
        b.close()
        w.shutdown()
        w.deleteLater()
        journal.close()
    theme.apply_theme(app, "light", False)


if __name__ == "__main__":
    main()
