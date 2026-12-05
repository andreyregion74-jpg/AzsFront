"""Снимки экранов резервуаров и уровнемеров из демо-режима (окно не показывается на экране).

Запуск: python tools/ui_shots_tanks.py  ->  data/ui_tanks_*.png. Демо-конфигурация и журнал во временной папке,
config.json не читается."""

from __future__ import annotations

import copy
import sys
import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402

from azsfront.controller import Journal, Station, default_config, runtime  # noqa: E402
from azsfront.levels.journal import Measure  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.mainmenu import MainMenu, demo_kassa, demo_tanks  # noqa: E402
from azsfront.ui.settings.calibration import CalibrationDialog, PreviewDialog  # noqa: E402
from azsfront.ui.tankspage import MeasureDialog, ReceiptDialog  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402

OUT = ROOT / "data"
CAL_FILE = ROOT / "tests" / "data" / "graduirovka_rez1.txt"


def grab(widget, name: str, size: tuple[int, int] | None = None) -> None:
    if size:
        widget.resize(*size)
    widget.setAttribute(Qt.WA_DontShowOnScreen, True)
    widget.show()
    QApplication.processEvents()
    path = OUT / f"ui_tanks_{name}.png"
    widget.grab().save(str(path))
    print(path)


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.apply_theme(app, "light", False)
    tmp = Path(tempfile.mkdtemp(prefix="azsfront-shots-"))
    raw = demo_tanks(demo_kassa(default_config(), tmp))
    journal = Journal(tmp / "journal.sqlite3")
    menu = MainMenu(Station(runtime(raw), journal), raw, journal, tmp / "config.json", demo=True)
    ws = Workstation(menu.station, runtime(raw), journal, kassa=menu.kassa, shift=menu.shift, gauges=menu.gauges,
                     tank_journal=menu.tank_journal)
    ws.prefs_path = None
    Workstation.ask_yes = staticmethod(lambda *_: True)             # «Заблокировать?» — да
    try:
        first = raw["tanks"][0]
        # вода в резервуаре 1 выше порога -> красная тревога; блокировка резервуара 2
        menu.tank_journal.add_measure(Measure(tank=int(first["number"]), at=datetime.now(), user="Демо",
                                              volume_l=Decimal(8000), level_mm=900, water_mm=120,
                                              water_l=Decimal(60), density=Decimal(740), temperature=Decimal(12)))
        ws.toggle_tank_block(2)
        menu.gauges.poll_once(force=True)
        ws._gauge_tanks()
        ws.refresh()
        grab(ws, "workstation", (1280, 1024))
        grab(ws.tank_strip, "strip", (ws.tank_strip.width() or 900, ws.tank_strip.sizeHint().height()))

        ws.open_page("Резервуары подробно")
        page = ws.overlay.body if hasattr(ws.overlay, "body") else None
        from azsfront.ui.tankspage import TanksDetailPage
        page = page if isinstance(page, TanksDetailPage) else ws.findChild(TanksDetailPage)
        page.update_view()
        grab(page, "detail", (1200, 500))

        d = page.make_measure_dialog(1)
        d.level_edit.setText("1200")
        d.water_mm_edit.setText("30")
        d.density_edit.setText("745")
        d.temp_edit.setText("11,5")
        grab(d, "measure_cal")
        d.close()
        bare = copy.deepcopy(page._cfg(2))
        bare.pop("calibration", None)
        d = MeasureDialog(bare, None, True, user="Демо")
        d.volume_edit.setText("9500")
        d.density_edit.setText("745")
        grab(d, "measure_nocal")
        d.close()

        d = page.make_receipt_dialog(1)
        d.ttn_l_edit.setText("12000")
        d.ttn_density_edit.setText("742")
        d.ttn_temp_edit.setText("10")
        d.ttn_mass_edit.setText("8904")
        grab(d, "receipt")
        d.close()

        tank1 = copy.deepcopy(raw["tanks"][0])
        tank1["calibration"] = {"points": [], "file": "", "loaded": ""}
        cd = CalibrationDialog(tank1, copy.deepcopy(raw["tanks"]))
        QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(CAL_FILE), "Струна+ (*.txt)"))
        PreviewDialog.exec = lambda self: 1                     # предпросмотр подтверждён
        cd._load_file()
        cd.select(len(cd.points()) // 2)
        grab(cd, "calibration", (1100, 700))
        cd.close()
    finally:
        ws.shutdown()
        ws.deleteLater()
        menu.gauges.stop()
        if menu.kassa is not None:
            menu.kassa.stop()
        journal.close()


if __name__ == "__main__":
    main()
