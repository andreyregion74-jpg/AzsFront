"""Показ скидок в демо: заказ 30 л АИ-92 по «банковская карта», налив на имитаторе, снимки и чек эмулятора.

Запуск: python tools/ui_shots_skidki_demo.py <папка для результатов>. Демо-конфигурация и база во временной папке,
config.json не читается, порты не открываются, окна на экране не показываются.
Результаты: skidki_01_zakaz.png, skidki_02_korzina.png, skidki_03_poslednyaya.png, skidki_kassa_emul.txt,
skidki_04_otchet.png."""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config, runtime  # noqa: E402
from azsfront.stationcfg import migrate  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.mainmenu import MainMenu, demo_discounts, demo_kassa, demo_session, demo_tanks  # noqa: E402
from azsfront.ui.shiftpage import ShiftPage  # noqa: E402


def snap(widget, path: Path, size: tuple[int, int] | None = None) -> None:
    if size:
        widget.resize(*size)
    widget.grab().save(str(path))
    print(path)


def pump_events(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.02)


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Укажите папку для результатов: python tools/ui_shots_skidki_demo.py <папка>")
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    theme.apply_theme(app, "light", False)
    tmp = Path(tempfile.mkdtemp(prefix="azsfront-skidki-"))
    raw = demo_tanks(demo_discounts(demo_kassa(default_config(), tmp)))
    raw["workstation"] = {"start_mode": "auto"}           # заказ стартует сам, как только снят пистолет
    raw["shift"] = {"reports_dir": str(tmp / "reports")}
    raw, _warnings = migrate(raw)                         # как в main(): топливо получает налоговую группу для чека
    journal = Journal(tmp / "journal.sqlite3")
    session = demo_session(journal)
    station = Station(runtime(raw), journal)
    menu = MainMenu(station, raw, journal, tmp / "config.json", demo=True, session=session)
    station.start()
    try:
        menu.setAttribute(Qt.WA_DontShowOnScreen, True)
        menu.resize(1280, 800)
        menu.show()
        menu.open_workstation()
        ws = menu.workstation
        pump_events(1.0)

        def keys(*seq):
            for k in seq:
                for ch in (k if isinstance(k, str) else [k]):
                    QTest.keyClick(ws.basis_dialog or ws.order_dialog or ws, ch)
            ws.wait_idle()
            pump_events(0.2)

        keys("1", "/")                                  # пост 1, окно «Основание»
        keys(Qt.Key_Down, Qt.Key_Return)                # «банковская карта»
        ws.order_dialog.fuel_buttons["АИ-92"].click()   # топливо
        pump_events(0.2)
        keys("30")                                      # 30 л
        dlg = ws.order_dialog
        print("Строка скидки:", dlg.discount_label.text(), "|", dlg.sum_label.text())
        snap(dlg, out / "skidki_01_zakaz.png")
        keys(Qt.Key_Return)                             # оформить заказ
        ws.refresh()
        pump_events(0.5)
        snap(menu, out / "skidki_02_korzina.png", (1280, 800))
        nz = station.find(1, 1)
        nz.line.emulator.lift(nz.addr)                  # снять пистолет: налив идёт на имитаторе
        for _ in range(600):                            # ждать конца налива (заказ закрывается сам)
            pump_events(0.1)
            if nz.order is None or nz.status.volume >= nz.order.value:
                break
        pump_events(1.0)
        nz.line.emulator.hang(nz.addr)                  # повесить пистолет
        pump_events(4.0)                                # итог, чек в очереди кассы
        ws.refresh()
        snap(menu, out / "skidki_03_poslednyaya.png", (1280, 800))
        receipts = tmp / "kassa_emul.txt"
        if receipts.exists():
            shutil.copy(receipts, out / "skidki_kassa_emul.txt")
            print(receipts.read_text(encoding="utf-8"))
        page = ShiftPage(menu)
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.resize(1280, 720)
        page.show()
        page.show_main()
        page.btn_reports.click()
        page.reports_page.open_report("discounts")
        QApplication.processEvents()
        snap(page, out / "skidki_04_otchet.png")
        page.close()
    finally:
        menu.close()
        menu.gauges.stop()
        if menu.kassa is not None:
            menu.kassa.stop()
        journal.close()


if __name__ == "__main__":
    main()
