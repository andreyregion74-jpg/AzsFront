"""Отчёт «Скидки»: разбивка скидок по видам, основанию и топливу за период. Без Qt."""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from .doc import INT, LITERS, MONEY, Col, Doc, Heading, Row, Table, Text, head_lines
from .files import stem
from .period import Ctx, Period, fills_in

TITLE = "Скидки"
ZERO = Decimal(0)
NONE_TEXT = "Скидок за период не было"


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value)) if value not in (None, "") else ZERO
    except InvalidOperation:
        return ZERO


def _applied(raw) -> list[dict]:
    """Список скидок налива из JSON; пусто или испорчено — пустой список."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def discounts_doc(ctx: Ctx, period: Period) -> Doc:
    acc: dict[tuple[int, str, str, str], list[Decimal]] = {}
    for f in fills_in(ctx.journal, period, ctx.now):
        basis, fuel = str(f.get("payment") or ""), str(f.get("fuel") or "")
        vol = _dec(f.get("volume"))
        for d in _applied(f.get("discounts")):
            try:
                code = int(d.get("code"))
            except (TypeError, ValueError):
                continue
            s = _dec(d.get("sum"))
            if not s:                       # нулевой вклад (старые строки журнала) — не строка отчёта
                continue
            a = acc.setdefault((code, str(d.get("name") or ""), basis, fuel), [ZERO, ZERO])
            a[0] += vol
            a[1] += s
    if acc:
        sections: list = [
            Heading("Скидки по видам"),
            Table([Col("Код", INT), Col("Скидка"), Col("Основание"), Col("Топливо"), Col("Литры", LITERS),
                   Col("Сумма скидки, ₽", MONEY)],
                  [Row([c, n, b, fu, v, s]) for (c, n, b, fu), (v, s) in sorted(acc.items())],
                  Row(["Итого", "", "", "", "", sum((s for _, s in acc.values()), ZERO)]))]
    else:
        sections = [Text([NONE_TEXT])]
    return Doc(TITLE, head_lines(ctx.station, period.label, period.range_text, ctx.by, ctx.now), sections,
               stem(TITLE, period.first, period.last, ctx.now))
