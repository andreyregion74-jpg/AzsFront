"""Акт технологического отпуска: наливы техников при проверке колонок. Без Qt, без сумм."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .doc import DATETIME, INT, LITERS, Col, Doc, Heading, Row, Table, Text, head_lines
from .files import stem
from .period import Period

TITLE = "Акт технологического отпуска"


@dataclass
class TechAct:
    start: datetime
    end: datetime
    rows: list[dict]
    totals: dict[str, Decimal]


def tech_act(journal, basis_name: str, start: datetime, end: datetime) -> TechAct:
    rows = journal.between(start, end, basis_name)
    totals: dict[str, Decimal] = {}
    for r in rows:
        totals[r["fuel"]] = totals.get(r["fuel"], Decimal(0)) + Decimal(r["volume"] or 0)
    return TechAct(start, end, rows, totals)


def default_period(now: datetime, shift=None, last=None) -> tuple[datetime, datetime]:
    """Текущая смена — с её открытия до now; смены нет — последняя закрытая; иначе с 00:00 суток до now."""
    if shift is not None:
        return datetime.fromisoformat(shift.opened_at), now
    if last is not None:
        return datetime.fromisoformat(last.opened_at), datetime.fromisoformat(last.closed_at)
    return now.replace(hour=0, minute=0, second=0, microsecond=0), now


def tech_act_doc(act: TechAct, station: str, operator: str = "", technician: str = "", organization: str = "",
                 period: Period | None = None, by: str = "", now: datetime | None = None) -> Doc:
    """Акт в общем виде `Doc`. Без `period` шапка — время акта и имя файла `akt_teh_<ггггммдд_ччммсс>`;
    с `period` (отчёт из каталога) — шапка смен и обычное имя отчёта."""
    now = now or datetime.now()
    f = "%d.%m.%Y %H:%M"
    rows = Table([Col("Пост", INT), Col("Пистолет", INT), Col("Топливо"), Col("Литры", LITERS), Col("Время", DATETIME)],
                 [Row([r["pump"], r["nozzle"], r["fuel"], Decimal(r["volume"] or 0), r["finished"]])
                  for r in act.rows])
    totals = Table([Col("Топливо"), Col("Литры", LITERS)], [Row([fuel, v]) for fuel, v in sorted(act.totals.items())])
    if period is None:
        head = head_lines(station, "", f"Период: {act.start.strftime(f)} — {act.end.strftime(f)}", by, now)
        file_stem = f"akt_teh_{now:%Y%m%d_%H%M%S}"
    else:
        head = head_lines(station, period.label, period.range_text, by, now)
        file_stem = stem(TITLE, period.first, period.last, now)
    return Doc(TITLE, head, [
        rows, Heading("Итого по топливу"), totals,
        Text([f"Оператор ____________ {operator}", f"Представитель {organization} ____________ {technician}"]),
    ], file_stem)
