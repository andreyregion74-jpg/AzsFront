"""Движение ГСМ: по резервуарам (начало, приход, расход ТРК, конец расчётный и по учёту), поступления, замеры. Без Qt."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from ..bases import load_bases
from ..levels.journal import TankJournal
from ..tanks import sold_between, stock_at
from .doc import DATETIME, INT, LITERS, NUMBER, Col, Doc, Heading, Row, Table, Text, head_lines
from .files import stem
from .period import Ctx, Period

TITLE = "Движение ГСМ"
ZERO = Decimal(0)


def fuel_movement_doc(ctx: Ctx, period: Period) -> Doc:
    head = head_lines(ctx.station, period.label, period.range_text, ctx.by, ctx.now)
    file_stem = stem(TITLE, period.first, period.last, ctx.now)
    try:
        sections = _sections(ctx, period)
    except Exception as e:  # noqa: BLE001 — ошибка чтения резервуаров не должна ронять отчёт
        sections = [Text([f"Резервуары: {e}"])]
    return Doc(TITLE, head, sections, file_stem)


def _sections(ctx: Ctx, period: Period) -> list:
    tj = TankJournal(ctx.journal)
    tech = {b.name for b in load_bases(ctx.config) if b.tech}
    start, end = period.start, period.end
    tanks = sorted(((int(t["number"]), str(t.get("fuel") or "")) for t in ctx.config.get("tanks") or []))

    rows: list[Row] = []
    receipts: list[tuple] = []
    measures: list[tuple] = []
    for number, fuel in tanks:
        opening = stock_at(ctx.config, ctx.journal, tj, tech, number, start)
        got = tj.receipts_between(number, start, end)
        income = sum((r.accepted_l for r in got), ZERO)
        outgo = sold_between(ctx.config, ctx.journal, tech, number,
                              start + timedelta(seconds=1), end)    # налив ровно в start уже в «на начало»
        calc = None if opening is None else opening + income - outgo
        book = stock_at(ctx.config, ctx.journal, tj, tech, number, end)     # по учёту — с учётом замеров
        diff = None if calc is None or book is None else book - calc
        rows.append(Row([number, fuel, opening, income, outgo, calc, book, diff], alarm=bool(diff)))
        receipts += [(r.at, r.id or 0, number, fuel, r) for r in got]
        measures += [(m.at, m.id or 0, number, m) for m in tj.measures_between(number, start, end)]

    tank_t = Table([Col("Резервуар", INT), Col("Топливо"), Col("На начало, л", LITERS), Col("Приход, л", LITERS),
                    Col("Расход ТРК, л", LITERS), Col("На конец расчёт, л", LITERS),
                    Col("На конец по учёту, л", LITERS), Col("Разница, л", LITERS)], rows)
    out: list = [Heading("Резервуары"), tank_t, Heading("Поступления")]

    receipts.sort(key=lambda x: x[:3])
    if receipts:
        out.append(Table([Col("Дата и время", DATETIME), Col("Резервуар", INT), Col("Топливо"),
                          Col("По ТТН, л", LITERS), Col("Плотность", NUMBER), Col("Температура", NUMBER),
                          Col("Масса, кг", NUMBER), Col("Принято, л", LITERS), Col("Продано при сливе, л", LITERS),
                          Col("Принял")],
                         [Row([r.at, n, fuel, r.doc_l, r.doc_density, r.doc_temperature, r.doc_mass_kg,
                               r.accepted_l, r.sold_l, r.user]) for _, _, n, fuel, r in receipts]))
    else:
        out.append(Text(["Поступлений не было"]))

    out.append(Heading("Замеры"))
    measures.sort(key=lambda x: x[:3])
    if measures:
        out.append(Table([Col("Дата и время", DATETIME), Col("Резервуар", INT), Col("Кто"), Col("Замер, л", LITERS),
                          Col("Расчёт, л", LITERS), Col("Разница, л", LITERS)],
                         [Row([m.at, n, m.user, m.volume_l, m.calc_l, m.diff_l]) for _, _, n, m in measures]))
    else:
        out.append(Text(["Замеров не было"]))
    return out
