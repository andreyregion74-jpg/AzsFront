"""Снимки интерфейса для проверки тем и крупного шрифта (реальная графика Windows, окно не показывается на экране).

Запуск: python tools/ui_shots_t1.py  ->  data/ui_t1_*.png. Демо-конфигурация, config.json не читается."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.bases import load_bases  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.basisdialog import BasisDialog  # noqa: E402
from azsfront.ui.postmodel import PostColor, PostView  # noqa: E402
from azsfront.ui.orderdialog import OrderDialog  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402

OUT = ROOT / "data"
VARIANTS = [("light", "light", False, (1280, 1024)), ("dark", "dark", False, (1280, 1024)),
            ("light_large", "light", True, (1280, 1024)), ("dark_large", "dark", True, (1280, 1024)),
            ("light_1920", "light", False, (1920, 1080)), ("light_large_1920", "light", True, (1920, 1080)),
            ("dark_large_1920", "dark", True, (1920, 1080))]


def grab(widget, path: Path) -> None:
    widget.setAttribute(Qt.WA_DontShowOnScreen, True)
    widget.show()
    QApplication.processEvents()
    widget.grab().save(str(path))
    print(path)


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    cfg = default_config()
    tmp = Path(tempfile.mkdtemp(prefix="azsfront-shots-"))
    for tag, name, large, size in VARIANTS:
        theme.apply_theme(app, name, large)
        journal = Journal(":memory:")
        st = Station(cfg, journal)
        w = Workstation(st, cfg, journal)
        w.prefs_path = None
        w.resize(*size)
        w.panel.emu_nozzle(up=True)                               # снят пистолет на выбранном посту
        w.board.post("demo", Level.RED, "ТРК 2: нет связи с колонкой", 2, now=w.clock())
        w.refresh()
        w.tick()
        colors = [PostColor.IDLE, PostColor.NOZZLE_UP, PostColor.FUELING]
        w.posts.set_views([PostView(pump=p, color=colors[(p - 1) % 3], fuel="АИ-92", order="500 ₽",
                                    liters="12,34" if colors[(p - 1) % 3] == PostColor.FUELING else "",
                                    amount="759,23" if colors[(p - 1) % 3] == PostColor.FUELING else "", fuel_bold=True)
                           for p in st.pumps()])
        grab(w, OUT / f"ui_t1_{tag}.png")
        nozzles = [n for n in st.nozzles if n.pump == w.selected]
        d = OrderDialog(w, nozzles, load_bases(cfg)[0], w.settings)
        grab(d, OUT / f"ui_t1_{tag}_order.png")
        d.close()
        b = BasisDialog(w, w.selected, w.bases, w.bases[0])
        grab(b, OUT / f"ui_t1_{tag}_basis.png")
        b.close()
        w.shutdown()
        w.deleteLater()
        if tag in ("light", "dark", "dark_large"):
            s = SettingsWindow(None, cfg, tmp / "config.json")
            s.resize(1280, 900)
            grab(s, OUT / f"ui_t1_{tag}_settings.png")
            s.close()
        journal.close()
    theme.apply_theme(app, "light", False)


if __name__ == "__main__":
    main()
