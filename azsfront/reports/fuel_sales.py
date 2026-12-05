"""Детальный отчёт по продажам ГСМ: наливы смен периода, итоги по топливу и основанию. Без Qt."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from ..kassa.journal import CHOICE, ERROR, NO_RECEIPT, PENDING, PRINTED, ReceiptJournal
from ..shift.journal import fills_of
from ..ui.postmodel import fmt_liters
from .doc import DATETIME, INT, LITERS, MONEY, Col, Doc, Heading, Row, Table, Text, head_lines
from .files import stem
from .period import Ctx, Period, outside

TITLE = "Детальный отчёт по продажам ГСМ"
ZERO = Decimal(0)
RECEIPT_TEXT = {PRINTED: "напечатан", NO_RECEIPT: "без чека", CHOICE: "не напечатан",
                PENDING: "не напечатан", ERROR: "не напечатан"}


def _dec(value) -> Decimal | None:
    """Число из записи журнала; пусто или мусор — `None`."""
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def fuel_sales_doc(ctx: Ctx, period: Period) -> Doc:
    now_iso = ctx.now.isoformat(timespec="seconds")
    fills: list[tuple[int, dict]] = []          # (номер смены, налив) — смена из перебора смен, не по времени
    seen: set = set()
    for shift in period.shifts:
        for f in fills_of(ctx.journal, shift, now_iso):
            if f.get("id") in seen:
                continue
            seen.add(f.get("id"))
            fills.append((shift.number, f))

    try:                                        # нет таблицы чеков / ошибка чтения — «—»
        states = ReceiptJournal(ctx.journal).states_by_fill([f["id"] for _, f in fills])
    except Exception:  # noqa: BLE001
        states = {}

    rows: list[Row] = []
    by_basis: dict[tuple[str, str], list[Decimal]] = {}
    by_fuel: dict[str, list[Decimal]] = {}
    for number, f in fills:
        vol, amt, price = _dec(f.get("volume")), _dec(f.get("amount")), _dec(f.get("price"))
        fuel, basis = str(f.get("fuel") or ""), str(f.get("payment") or "")
        base, disc = _dec(f.get("base_price")), _dec(f.get("discount")) or ZERO   # старые наливы: «—» и 0
        rows.append(Row([f.get("finished"), number, f.get("pump"), f.get("nozzle"), fuel, basis, price, base, vol,
                         amt, disc, RECEIPT_TEXT.get(states.get(f.get("id")), "—")]))
        v, a = vol or ZERO, amt or ZERO                 # пустое — ноль, строка остаётся
        for acc in (by_basis.setdefault((fuel, basis), [ZERO, ZERO, ZERO]),
                    by_fuel.setdefault(fuel, [ZERO, ZERO, ZERO])):
            acc[0] += v
            acc[1] += a
            acc[2] += disc

    fills_t = Table([Col("Дата и время", DATETIME), Col("Смена", INT), Col("ТРК", INT), Col("Пист.", INT),
                     Col("Топливо"), Col("Основание"), Col("Цена", MONEY), Col("Цена без скидки", MONEY),
                     Col("Литры", LITERS), Col("Сумма, ₽", MONEY), Col("Скидка, ₽", MONEY), Col("Чек")], rows)
    basis_t = Table([Col("Топливо"), Col("Основание"), Col("Литры", LITERS), Col("Сумма, ₽", MONEY),
                     Col("Скидка, ₽", MONEY)],
                    [Row([fu, ba, v, a, d]) for (fu, ba), (v, a, d) in sorted(by_basis.items())])
    fuel_t = Table([Col("Топливо"), Col("Литры", LITERS), Col("Сумма, ₽", MONEY), Col("Скидка, ₽", MONEY)],
                   [Row([fu, v, a, d]) for fu, (v, a, d) in sorted(by_fuel.items())],
                   Row(["Всего", sum((v for v, _, _ in by_fuel.values()), ZERO),
                        sum((a for _, a, _ in by_fuel.values()), ZERO),
                        sum((d for _, _, d in by_fuel.values()), ZERO)]))
    count, liters = outside(ctx.journal, period)
    return Doc(TITLE, head_lines(ctx.station, period.label, period.range_text, ctx.by, ctx.now),
               [Heading("Наливы"), fills_t, Heading("Итоги по топливу и основанию"), basis_t,
                Heading("Итоги по топливу"), fuel_t, Text([f"Наливы вне смен: {count}, {fmt_liters(liters)} л"])],
               stem(TITLE, period.first, period.last, ctx.now))
