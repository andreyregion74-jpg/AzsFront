"""PDF сменного отчёта демо-смены и PNG его страниц (окно не показывается, COM-портов нет).

Запуск: python tools/pdf_shift_report_demo.py <папка>. Демо-конфигурация и база во временной папке, config.json не
читается. В открытой смене: наливы на разных основаниях оплаты, ручной замер и один приём топлива.
Пишет shift_report.pdf и shift_report_<n>.png, печатает число страниц."""

from __future__ import annotations

import sys
import tempfile
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config, runtime  # noqa: E402
from azsfront.levels.journal import Measure, Receipt  # noqa: E402
from azsfront.reports import pdf_out  # noqa: E402
from azsfront.stationcfg import migrate  # noqa: E402
from azsfront.reports.doc import is_wide  # noqa: E402
from azsfront.reports.html_out import to_html  # noqa: E402
from azsfront.reports.shift_report import shift_doc, shift_report  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.mainmenu import MainMenu, demo_kassa, demo_session, demo_tanks  # noqa: E402
from azsfront.ui.shiftpage import ShiftPage  # noqa: E402


def put_fill(journal: Journal, at: datetime, nozzle: dict, volume: str, amount: str, payment: str) -> None:
    iso = at.isoformat(timespec="seconds")
    journal.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (iso, iso, nozzle["pump"], nozzle["number"], nozzle["fuel"], volume, amount, payment))
    journal.db.commit()


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Укажите папку для файлов: python tools/pdf_shift_report_demo.py <папка>")
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    theme.apply_theme(app, "light", False)
    tmp = Path(tempfile.mkdtemp(prefix="azsfront-pdf-"))
    raw = migrate(demo_tanks(demo_kassa(default_config(), tmp)))[0]     # основаниям оплаты нужен "kind"
    raw["shift"] = {"reports_dir": str(tmp / "reports")}
    journal = Journal(tmp / "journal.sqlite3")
    session = demo_session(journal)
    menu = MainMenu(Station(runtime(raw), journal), raw, journal, tmp / "config.json", demo=True, session=session)
    try:
        config = runtime(raw)
        nozzles = [n for line in config["lines"] for n in line["nozzles"]]
        bases = [b for b, p in (config.get("payments") or {}).items() if not p.get("tech")] or ["наличные"]
        time.sleep(3)                                     # наливы, замер и приём — «в прошлом», до «сейчас»
        now = menu.shift.clock_now()
        for i, n in enumerate(nozzles[:8]):
            vol = 20 + 7 * i
            put_fill(journal, now - timedelta(seconds=3, milliseconds=100 - 10 * i), n, str(vol), str(vol * 55),
                     bases[i % len(bases)])
        tank = config["tanks"][0]
        menu.tank_journal.add_measure(Measure(tank=int(tank["number"]), at=now - timedelta(seconds=2),
                                              user=session.full_name, volume_l=Decimal("5400"),
                                              density=Decimal("745.0"), temperature=Decimal("14")))
        menu.tank_journal.add_receipt(Receipt(tank=int(tank["number"]), started_at=now - timedelta(seconds=2),
                                              at=now - timedelta(seconds=1), user=session.full_name,
                                              accepted_l=Decimal("4000"), doc_l=Decimal("4010"),
                                              doc_density=Decimal("745.0"), density=Decimal("745.0"),
                                              temperature=Decimal("14")))
        page = ShiftPage(menu)
        ctx = page._ctx()
        doc = shift_doc(shift_report(ctx.sj, ctx.journal, ctx.config, page._shown(), ctx.now), ctx.station, ctx.by,
                        ctx.now, config=ctx.config)
        pdf = out / "shift_report.pdf"
        pdf_out.save_pdf(to_html(doc), pdf, is_wide(doc))
        import pymupdf
        with pymupdf.open(str(pdf)) as d:
            print(f"страниц: {d.page_count}")
            print(pdf)
            for i, p in enumerate(d, 1):
                png = out / f"shift_report_{i}.png"
                p.get_pixmap(dpi=110).save(str(png))
                print(png)
        page.close()
    finally:
        menu.gauges.stop()
        if menu.kassa is not None:
            menu.kassa.stop()
        journal.close()


if __name__ == "__main__":
    main()
