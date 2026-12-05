"""Архив продаж ГСМ (окно «Продажи»): строки наливов с заказом и фактом, отбор, итоги, документ отчёта. Без Qt."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from ..protocols.common import PresetKind
from ..reports.doc import DATETIME, INT, LITERS, MONEY, Col, Doc, Row, Table, Text, head_lines
from ..tanks import Tank, tank_for

ZERO = Decimal(0)
CENT = Decimal("0.01")


def _dec(value) -> Decimal | None:
    """Число из записи журнала; пусто или мусор — `None`."""
    if value in (None, ""):
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


@dataclass(frozen=True)
class SaleRow:
    fill_id: int
    finished: str
    basis: str
    pump: int
    nozzle: int
    tank: int | None
    fuel: str
    order_price: Decimal | None
    order_volume: Decimal | None
    order_amount: Decimal | None
    price: Decimal | None
    volume: Decimal | None
    amount: Decimal | None
    discount: Decimal
    overfill: bool
    underfill: bool


def _int(value) -> int:
    """Целое из записи журнала; мусор — 0 (строка остаётся)."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _order(kind: str, value: Decimal | None, price: Decimal | None) -> tuple[Decimal | None, Decimal | None]:
    """(литры, сумма) заказа: литры × цена, рубли / цена, «полный бак» — нули; без заказа — пусто."""
    if kind == PresetKind.FULL.value:
        return ZERO, ZERO
    if value is None:
        return None, None
    try:
        if kind == PresetKind.VOLUME.value:
            return value, (value * price).quantize(CENT, ROUND_HALF_UP) if price is not None else None
        if kind == PresetKind.MONEY.value:
            return (value / price).quantize(CENT, ROUND_HALF_UP) if price else None, value
    except InvalidOperation:                    # нелепые числа (за 28 знаков) — расчётная ячейка пуста
        return (value, None) if kind == PresetKind.VOLUME.value else (None, value)
    return None, None


def sale_row(fill: dict, tank: int | None) -> SaleRow:
    """Строка архива из записи журнала `fills`. Цена заказа — цена налива (ушла на колонку)."""
    price = _dec(fill.get("price"))
    volume, amount = _order(str(fill.get("preset_kind") or ""), _dec(fill.get("preset_value")), price)
    return SaleRow(int(fill.get("id") or 0), str(fill.get("finished") or ""), str(fill.get("payment") or ""),
                   _int(fill.get("pump")), _int(fill.get("nozzle")), tank, str(fill.get("fuel") or ""),
                   price, volume, amount, price, _dec(fill.get("volume")), _dec(fill.get("amount")),
                   _dec(fill.get("discount")) or ZERO, str(fill.get("overfill") or "0") not in ("0", ""),
                   str(fill.get("underfilled") or "") == "1")


def load(journal, start: datetime, end: datetime, config: dict, tanks: list[Tank]) -> list[SaleRow]:
    """Наливы с finished в [start, end] строками архива; резервуар — по привязке пистолета (нет — пусто)."""
    out = []
    for f in journal.between(start, end):
        t = tank_for(_int(f.get("pump")), _int(f.get("nozzle")), str(f.get("fuel") or ""), config, tanks)
        out.append(sale_row(f, t.number if t is not None else None))
    return out


SORTS: dict[str, str] = {"time": "По времени", "pump": "По ТРК", "fuel": "По топливу", "basis": "По основанию"}


@dataclass(frozen=True)
class Filters:
    bases: frozenset[str] = frozenset()     # пусто — все
    fuels: frozenset[str] = frozenset()     # пусто — все
    pumps: frozenset[int] = frozenset()     # пусто — все
    cash: bool = True                       # «Наличный расчёт»
    cashless: bool = True                   # «Безналичный расчёт»
    overfill: bool = False                  # «Переливы»
    underfill: bool = False                 # «Недоливы»
    sort: str = "time"                      # ключ SORTS


def _passes(r: SaleRow, f: Filters, cashless: set[str]) -> bool:
    if f.bases and r.basis not in f.bases or f.fuels and r.fuel not in f.fuels or f.pumps and r.pump not in f.pumps:
        return False
    if not (f.cashless if r.basis in cashless else f.cash):     # неизвестное основание — наличный
        return False
    if f.overfill or f.underfill:
        return f.overfill and r.overfill or f.underfill and r.underfill
    return True


_SORT_KEY = {"time": lambda r: (), "pump": lambda r: (r.pump,), "fuel": lambda r: (r.fuel,),
             "basis": lambda r: (r.basis,)}


def select(rows: list[SaleRow], f: Filters, cashless: set[str]) -> list[SaleRow]:
    """Отбор по фильтрам; сортировка по выбранному полю, внутри — по времени и id."""
    key = _SORT_KEY.get(f.sort, _SORT_KEY["time"])
    return sorted((r for r in rows if _passes(r, f, cashless)), key=lambda r: (*key(r), r.finished, r.fill_id))


@dataclass(frozen=True)
class Totals:
    count: int
    order_volume: Decimal
    order_amount: Decimal
    volume: Decimal
    amount: Decimal
    discount: Decimal


def totals(rows: list[SaleRow]) -> Totals:
    """Итоги; пустые числа — как 0."""
    def s(attr: str) -> Decimal:
        return sum((getattr(r, attr) or ZERO for r in rows), ZERO)
    return Totals(len(rows), s("order_volume"), s("order_amount"), s("volume"), s("amount"), s("discount"))


def choices(rows: list[SaleRow], config: dict, bases: list) -> tuple[list[str], list[str], list[int]]:
    """Значения списков «…»: основания, топлива и посты из config плюс встреченные в наливах; без повторов."""
    nozzles = [(nz.get("pump"), nz.get("fuel")) for line in config.get("lines") or []
               for nz in line.get("nozzles") or []]
    nozzles += [(p.get("number"), nz.get("fuel")) for p in config.get("pumps") or [] for nz in p.get("nozzles") or []]
    names = {b.name for b in bases} | {r.basis for r in rows}
    fuels = {str(fu) for _, fu in nozzles if fu} | {r.fuel for r in rows}
    pumps = {int(p) for p, _ in nozzles if p is not None} | {r.pump for r in rows}
    return sorted(n for n in names if n), sorted(f for f in fuels if f), sorted(pumps)


TITLE = "Архив продаж ГСМ"
_F = "%d_%m_%Y %H_%M"


def _listed(values) -> str:
    return ", ".join(str(v) for v in sorted(values)) if values else "все"


def filter_text(f: Filters) -> str:
    """Отбор одной строкой для шапки отчёта."""
    pay = ", ".join(t for on, t in ((f.cash, "наличный"), (f.cashless, "безналичный")) if on) or "нет"
    parts = [f"основание: {_listed(f.bases)}", f"топливо: {_listed(f.fuels)}", f"ТРК: {_listed(f.pumps)}",
             f"платежи: {pay}"]
    parts += [t for on, t in ((f.overfill, "переливы"), (f.underfill, "недоливы")) if on]
    parts.append(f"сортировка: {SORTS.get(f.sort, SORTS['time']).lower()}")
    return "; ".join(parts)


COLS = [Col("Дата и время", DATETIME), Col("Основание"), Col("ТРК", INT), Col("Рез."), Col("Топливо"),
        Col("З. цена", MONEY), Col("З. литры", LITERS), Col("З. сумма", MONEY), Col("Ф. цена", MONEY),
        Col("Ф. литры", LITERS), Col("Ф. сумма", MONEY), Col("Скидка, ₽", MONEY)]


def _blank(v):
    return "" if v is None else v


def row_values(r: SaleRow) -> list:
    """Значения строки по столбцам `COLS`; пустое число — пустая ячейка."""
    return [r.finished or "", r.basis, r.pump, _blank(r.tank), r.fuel] + [
        _blank(v) for v in (r.order_price, r.order_volume, r.order_amount, r.price, r.volume, r.amount, r.discount)]


def archive_doc(rows: list[SaleRow], tot: Totals, f: Filters, station: str, start: datetime, end: datetime, by: str,
                now: datetime) -> Doc:
    period = f"Период: {start:%d.%m.%Y %H:%M} — {end:%d.%m.%Y %H:%M}"
    total = Row(["", f"Итого ({tot.count})", "", "", "", "", tot.order_volume, tot.order_amount, "", tot.volume,
                 tot.amount, tot.discount])
    table = Table(COLS, [Row(row_values(r), alarm=r.overfill) for r in rows], total)
    return Doc(TITLE, head_lines(station, "", period, by, now), [Text([f"Отбор: {filter_text(f)}"]), table],
               f"{TITLE} {start.strftime(_F)} — {end.strftime(_F)} от {now:%d_%m_%Y %H_%M_%S}", landscape=True)
