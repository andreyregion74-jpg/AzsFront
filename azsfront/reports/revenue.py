"""Отчёт «Выручка и наличные»: по сменам периода и по основаниям оплаты. Без Qt."""
from __future__ import annotations

from decimal import Decimal

from ..shift.cash import cash_summary, to_next_of
from ..shift.journal import fills_of
from ..ui.postmodel import fmt_liters
from .doc import DATETIME, INT, LITERS, MONEY, Col, Doc, Heading, Row, Table, Text, head_lines
from .files import stem
from .period import Ctx, Period, fills_in, outside

TITLE = "Выручка и наличные"
ZERO = Decimal(0)


def _dec(value) -> Decimal:
    """Число из записи журнала; пусто или мусор — ноль."""
    try:
        return Decimal(str(value)) if value not in (None, "") else ZERO
    except ArithmeticError:
        return ZERO


def _previous(ctx: Ctx, shift):
    """Предыдущая смена по id (может лежать вне периода)."""
    older = [s for s in ctx.sj.all() if s.id < shift.id]
    return max(older, key=lambda s: s.id) if older else None


def revenue_doc(ctx: Ctx, period: Period) -> Doc:
    now_iso = ctx.now.isoformat(timespec="seconds")
    rows: list[Row] = []
    sums = [ZERO] * 7                       # наличные ГСМ, безнал, доп., внесено, выручка, банк, касса
    missing: list[int] = []
    last_to_next = None
    for s in period.shifts:
        prev = _previous(ctx, s)
        prev_next = to_next_of(ctx.sj, ctx.config, ctx.journal, prev) if prev else ZERO
        mv = ctx.sj.cash(s.id)
        c = cash_summary(ctx.config, fills_of(ctx.journal, s, now_iso), prev_next, mv)
        head = [s.number, s.opened_at, s.closed_at or None, s.opened_by]
        sums[0] += c.fuel_cash
        sums[1] += c.cashless
        if mv is None:                      # нет движения наличных: красная строка, итоги по ней не считаем
            missing.append(s.number)
            rows.append(Row(head + [c.fuel_cash, c.cashless] + [None] * 5, alarm=True))
            last_to_next = None
            continue
        collected = c.to_bank + c.to_office                # инкассация (прежние «в банк» и «в кассу предприятия»)
        for i, v in enumerate((c.extra, c.cash_in, c.revenue, collected), start=2):
            sums[i] += v
        last_to_next = c.to_next
        rows.append(Row(head + [c.fuel_cash, c.cashless, c.extra, c.cash_in, c.revenue, collected, c.to_next]))

    known = len(missing) < len(period.shifts)          # есть хоть одна смена с движением
    mv_sums = sums[2:6] if known else [None] * 4       # нет движения нигде — «—», а не нули
    shifts_t = Table([Col("Смена", INT), Col("Открыта", DATETIME), Col("Закрыта", DATETIME), Col("Старший"),
                      Col("Наличные за ГСМ, ₽", MONEY), Col("Безналичные, ₽", MONEY), Col("Доп. выручка, ₽", MONEY),
                      Col("Внесено, ₽", MONEY), Col("Итого выручка, ₽", MONEY), Col("Инкассация, ₽", MONEY),
                      Col("К передаче, ₽", MONEY)], rows,
                     Row(["Итого", "", "", "", sums[0], sums[1], *mv_sums, last_to_next],
                         alarm=known and bool(missing)))     # часть смен без движения: итог неполный

    by_basis: dict[str, list[Decimal]] = {}
    for f in fills_in(ctx.journal, period, ctx.now):
        acc = by_basis.setdefault(str(f.get("payment") or ""), [ZERO, ZERO, ZERO])
        acc[0] += _dec(f.get("volume"))
        acc[1] += _dec(f.get("amount"))
        acc[2] += _dec(f.get("discount"))
    basis_t = Table([Col("Основание"), Col("Литры", LITERS), Col("Сумма, ₽", MONEY), Col("Скидка, ₽", MONEY)],
                    [Row([b, v, a, d]) for b, (v, a, d) in sorted(by_basis.items())],
                    Row(["Итого", sum((v for v, _, _ in by_basis.values()), ZERO),
                         sum((a for _, a, _ in by_basis.values()), ZERO),
                         sum((d for _, _, d in by_basis.values()), ZERO)]))

    sections: list = [Heading("По сменам"), shifts_t]
    if missing:
        sections.append(Text(["Не введено движение наличных: смены № " + ", ".join(map(str, missing))]))
    count, liters = outside(ctx.journal, period)
    sections += [Heading("По основаниям"), basis_t, Text([f"Наливы вне смен: {count}, {fmt_liters(liters)} л"])]
    return Doc(TITLE, head_lines(ctx.station, period.label, period.range_text, ctx.by, ctx.now), sections,
               stem(TITLE, period.first, period.last, ctx.now))
