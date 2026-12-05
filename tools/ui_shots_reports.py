"""Снимки страницы «Отчёты» окна «Смена» из демо-режима: по снимку на каждый отчёт (окна не показываются на экране).

Запуск: python tools/ui_shots_reports.py <папка для PNG>. Демо-конфигурация и база во временной папке,
config.json не читается, порты не открываются."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config, runtime  # noqa: E402
from azsfront.reports import catalog  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.mainmenu import MainMenu, demo_kassa, demo_session, demo_tanks  # noqa: E402
from azsfront.ui.shiftpage import ShiftPage  # noqa: E402


def grab(widget, out: Path, name: str, size: tuple[int, int] | None = None) -> None:
    if size:
        widget.resize(*size)
    widget.setAttribute(Qt.WA_DontShowOnScreen, True)
    widget.show()
    QApplication.processEvents()
    path = out / f"ui_reports_{name}.png"
    widget.grab().save(str(path))
    print(path)


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Укажите папку для снимков: python tools/ui_shots_reports.py <папка>")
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
        page = ShiftPage(menu)
        page.resize(1280, 720)
        page.show_main()
        page.btn_reports.click()                          # «Смена» → «Отчёты»
        for kind in catalog.REPORTS:
            page.reports_page.open_report(kind.key)
            grab(page, out, kind.key)
        page.close()
    finally:
        menu.gauges.stop()
        if menu.kassa is not None:
            menu.kassa.stop()
        journal.close()


if __name__ == "__main__":
    main()
