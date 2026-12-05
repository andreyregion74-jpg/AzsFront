"""Снимки главного окна для сверки с макетами (светлый v7, тёмный dark_v2): все 9 состояний ТРК, выбранная ТРК,
резервуары в норме / меньше половины / критический / без данных, обе темы, 1280×720 и 1920×1080.

Запуск: python tools/ui_shots_main.py [папка]  ->  main_<тема>_<размер>.png. Демо-конфигурация, config.json
не читается; окно на экран не выводится."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.tanks import TankView  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.postmodel import PostColor, PostView  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402

SIZES = [(1280, 720), (1920, 1080)]
# (цвет модели, топливо, заказ, пояснение, литры, сумма) — по строкам макета
ROWS = [
    (PostColor.OFFLINE, "Аи-92-К5 / Аи-95-К5", "", "нет связи", "", ""),
    (PostColor.BLOCKED, "Аи-92-К5 / Аи-95-К5", "", "блокировка оператором", "", ""),
    (PostColor.NOZZLE_UP, "Аи-95-К5", "", "▲ СНЯТ ПИСТОЛЕТ Аи-95-К5", "", ""),
    (PostColor.FUELING, "Аи-95-К5 / Аи-92-К5 / ДТ-3-К5", "20 л", "", "12,44", "= 780,00"),
    (PostColor.UNDERFILL, "ДТ-К5", "40 л", "расхождение: 40,00 → 38,70 л", "38,70", "2 440,10"),
    (PostColor.FAULT, "ДТ-В-К5", "", "аварийный останов ТРК 6", "", ""),
    (PostColor.DOSE_SET, "Аи-92-К5", "20 л", "▼ СНИМИТЕ ПИСТОЛЕТ", "", ""),
    (PostColor.IDLE, "Аи-95-К5 / Аи-92-К5", "", "", "", ""),
    (PostColor.DISABLED, "Аи-92-К5", "", "", "", ""),
]


def tanks() -> list[TankView]:
    d = Decimal
    return [
        TankView(1, "ДТ-3-К5", d(0), d(8270), 0.0, True, level_mm=d(0), water_l=d(0)),
        TankView(2, "ДТ-Л-К5", d(7225), d(7770), 0.31, False, level_mm=d(184), water_l=d(310)),
        TankView(3, "ДТ-К5", d(47982), d(10672), 0.82, False, level_mm=d(1990), water_l=d(1896)),
        TankView(4, "ДТ-В-К5", d(7362), d(71911), 0.09, False, level_mm=d(638), water_l=d(262)),
        TankView(5, "ГАЗ", d(0), d(0), 0.0, False, offline=True),
        TankView(6, "Аи-95-К5", d(9064), d(6187), 0.59, False, level_mm=d(931), water_l=d(375)),
    ]


def grab(widget, path: Path) -> None:
    widget.setAttribute(Qt.WA_DontShowOnScreen, True)
    widget.show()
    QApplication.processEvents()
    widget.grab().save(str(path))
    print(path)


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data"
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    cfg = default_config()
    line = cfg["lines"][0]                         # девять ТРК на одной линии имитатора
    line["nozzles"] = [{"addr": i, "pump": i, "number": 1, "fuel": "АИ-92", "price": "61.50"}
                       for i in range(1, len(ROWS) + 1)]
    cfg["lines"] = [line]
    for name in ("light", "dark"):
        for size in SIZES:
            theme.apply_theme(app, name, False)
            journal = Journal(":memory:")
            st = Station(cfg, journal)
            w = Workstation(st, cfg, journal)
            w.prefs_path = None
            w.resize(*size)
            w.tank_strip.setVisible(True)
            w.tank_strip.set_views(tanks())
            w.board.post("demo", Level.GREY, "Резервуар 2 ДТ-Л-К5: мёртвый остаток", None, now=w.clock())
            w.status.set_indicator("kkt", "Касса", "ok")
            w.refresh()
            w.tick()
            views = [PostView(pump=i + 1, color=c, fuel=f, order=o, problem=pr, liters=li, amount=am, fuel_bold=True)
                     for i, (c, f, o, pr, li, am) in enumerate(ROWS)]
            w.posts.set_views(views)
            w.posts.mark_selected(4)                   # выбранная — ТРК 4 «Налив», как в макетах
            w.panel.update_for(4, views[3])
            grab(w, out / f"main_{name}_{size[0]}x{size[1]}.png")
            w.shutdown()
            w.deleteLater()
            journal.close()
    theme.apply_theme(app, "light", False)


if __name__ == "__main__":
    main()
