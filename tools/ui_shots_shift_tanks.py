"""Снимки окна «Смена» с блоком «Резервуарный парк» из демо-режима (окно не показывается на экране).

Запуск: python tools/ui_shots_shift_tanks.py <папка для PNG>. Демо-конфигурация и база во временной папке,
config.json не читается, COM-портов нет. В открытой смене записываются несколько наливов и один ручной замер."""

from __future__ import annotations

import sys
import tempfile
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config, runtime  # noqa: E402
from azsfront.levels.journal import Measure  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.mainmenu import MainMenu, demo_kassa, demo_session, demo_tanks  # noqa: E402
from azsfront.ui.shiftpage import ShiftPage  # noqa: E402


def grab(widget, out: Path, name: str) -> None:
    widget.setAttribute(Qt.WA_DontShowOnScreen, True)
    widget.show()
    QApplication.processEvents()
    path = out / f"ui_shift_tanks_{name}.png"
    widget.grab().save(str(path))
    print(path)


def put_fill(journal: Journal, at: datetime, nozzle: dict, volume: str) -> None:
    iso = at.isoformat(timespec="seconds")
    journal.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (iso, iso, nozzle["pump"], nozzle["number"], nozzle["fuel"], volume, "0", "наличные"))
    journal.db.commit()


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Укажите папку для снимков: python tools/ui_shots_shift_tanks.py <папка>")
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    theme.apply_theme(app, "light", False)
    tmp = Path(tempfile.mkdtemp(prefix="azsfront-shots-"))
    raw = demo_tanks(demo_kassa(default_config(), tmp))
    raw["shift"] = {"reports_dir": str(tmp / "reports")}
    journal = Journal(tmp / "journal.sqlite3")
    session = demo_session(journal)                       # вошёл «Демо Кассир»; смена открыта сама
    menu = MainMenu(Station(runtime(raw), journal), raw, journal, tmp / "config.json", demo=True, session=session)
    try:
        config = runtime(raw)
        nozzles = [n for line in config["lines"] for n in line["nozzles"]]
        time.sleep(3)                                     # наливы и замер — «в прошлом», до «сейчас» окна
        now = menu.shift.clock_now()
        for i, n in enumerate(nozzles[:4]):               # пара наливов в смене
            put_fill(journal, now - timedelta(seconds=2, milliseconds=100 - 20 * i), n, str(20 + 7 * i))
        tank = config["tanks"][0]
        menu.tank_journal.add_measure(Measure(tank=int(tank["number"]), at=now - timedelta(seconds=1),
                                              user=session.full_name, volume_l=Decimal("5400"),
                                              density=Decimal("745.0"), temperature=Decimal("14")))
        page = ShiftPage(menu)
        page.resize(1280, 720)                            # окно «Смена» — без прокрутки в 1280×720
        page.show_main()
        grab(page, out, "first")
        if len(config["tanks"]) > 1:
            page.tanks_block.tank_buttons[1].click()
            grab(page, out, "second")
        for name in ("dark", "bold"):                     # три темы: светлая, тёмная, жирный текст
            theme.apply_theme(app, name, False)
            page.restyle()
            page.refresh()
            grab(page, out, name)
        theme.apply_theme(app, "light", False)
        page.close()
    finally:
        menu.gauges.stop()
        if menu.kassa is not None:
            menu.kassa.stop()
        journal.close()


if __name__ == "__main__":
    main()
