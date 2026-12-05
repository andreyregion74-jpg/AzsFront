"""Снимки задачи 3: нижняя строка с индикаторами и сообщением (реальная графика Windows).

Запуск: python tools/ui_shots_t3.py  ->  data/ui_t3_*.png. Демо-конфигурация, config.json не читается."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from ui_shots_t1 import grab  # noqa: E402

OUT = ROOT / "data"
VARIANTS = [("light", "light", False, (1280, 1024)), ("light_large_tile", "light", True, (1280, 1024)),
            ("dark_large", "dark", True, (1280, 1024))]
LONG = "ТРК 1: колонка передала налив после аварийного сброса — сверьте с записью оператора, проверьте журнал и кассу"


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    cfg = default_config()
    cfg["tanks"][0]["low"] = 7000
    for tag, name, large, size in VARIANTS:
        theme.apply_theme(app, name, large)
        journal = Journal(":memory:")
        st = Station(cfg, journal)
        w = Workstation(st, cfg, journal)
        w.prefs_path = None
        w.resize(*size)
        w.status.set_indicator("kkt", "Касса: АТОЛ", "ok")
        w.status.set_indicator("ofd", "ОФД: нет связи", "bad")
        w.board.post("x", Level.RED, LONG if tag == "dark_large" else "Нет связи с ТРК 3", 3, now=w.clock())
        if "tile" in tag:
            w.panel.btn_more.click()
        w.tick()
        grab(w, OUT / f"ui_t3_{tag}.png")
        w.shutdown()
        w.deleteLater()
        journal.close()
    theme.apply_theme(app, "light", False)


if __name__ == "__main__":
    main()
