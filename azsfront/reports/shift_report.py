"""Сменный отчёт (раздел 12 спецификации): счётчики со сверкой, реализация, резервуары, чеки, наличные. Без Qt."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from ..bases import load_bases, shift_settings
from ..clockwatch import clock_events_for
from ..levels.journal import Receipt, TankJournal
from ..levels.shift_tanks import TankShift, shift_tanks
from ..shift.cash import CashSummary, cash_summary, to_next_of
from ..shift.counters import CounterRow, reconcile
from ..shift.journal import fills_of
from ..shift.model import Shift
from .doc import DATETIME, GROUP, INT, LITERS, MONEY, NUMBER, SUBTOTAL, Col, Doc, Heading, Row, Table, Text, head_lines
from .files import stem

ZERO = Decimal(0)
NO_CASH_TEXT = "Не введено движение наличных денег"


@dataclass
class ShiftReport:
    shift: Shift
    period_end: str
    counters: list[CounterRow]
    sales: dict[tuple[str, str], tuple[Decimal, Decimal, Decimal]]   # (топливо, основание) -> (л, ₽, скидка ₽)
    cash_total: Decimal
    cashless_total: Decimal
    tech_liters: Decimal
    tanks: list[TankShift] = field(default_factory=list)
    fuel_receipts: list[Receipt] = field(default_factory=list)   # приёмы топлива за смену, по времени слива
    cash: CashSummary | None = None
    tanks_error: str = ""           # текст ошибки расчёта резервуаров (разделы резервуаров и поступлений заменяются строкой)
    clock_events: list = field(default_factory=list)    # переводы системного времени за смену (clockwatch.ClockEvent)


def _previous(sj, shift: Shift) -> Shift | None:
    older = [s for s in sj.all() if s.id < shift.id]
    return max(older, key=lambda s: s.id) if older else None


def _money(value) -> Decimal:
    """Скидка налива: пусто или мусор (старые наливы) — ноль."""
    try:
        return Decimal(str(value)) if value not in (None, "") else ZERO
    except ArithmeticError:
        return ZERO


def shift_report(sj, journal, config: dict, shift: Shift, now: datetime) -> ShiftReport:
    now_iso = now.isoformat(timespec="seconds")
    end = shift.closed_at or now_iso
    fills = fills_of(journal, shift, now_iso)
    counters = reconcile(sj.counters(shift.id), fills, shift_settings(config)["counter_tolerance"],
                         is_open=shift.is_open)

    tech_names = {b.name for b in load_bases(config) if b.tech}
    sales: dict[tuple[str, str], tuple[Decimal, Decimal, Decimal]] = {}
    tech_liters = ZERO
    for f in fills:
        key = (str(f.get("fuel") or ""), str(f.get("payment") or ""))
        vol, amt = Decimal(str(f.get("volume") or 0)), Decimal(str(f.get("amount") or 0))
        disc = _money(f.get("discount"))
        old = sales.get(key, (ZERO, ZERO, ZERO))
        sales[key] = (old[0] + vol, old[1] + amt, old[2] + disc)
        if key[1] in tech_names:
            tech_liters += vol

    prev = _previous(sj, shift)
    prev_next = to_next_of(sj, config, journal, prev) if prev else ZERO
    mv = sj.cash(shift.id)
    summary = cash_summary(config, fills, prev_next, mv)

    # резервуарный парк за смену — у любой смены (от открытия до закрытия, у открытой — до сейчас)
    tanks, receipts, tanks_error = [], [], ""
    try:
        start, stop = datetime.fromisoformat(shift.opened_at), datetime.fromisoformat(end)
        tj = TankJournal(journal)
        got = shift_tanks(config, journal, tj, tech_names, start, stop)
        for t in config.get("tanks") or []:
            receipts += tj.receipts_between(int(t["number"]), start, stop)
        receipts.sort(key=lambda x: x.at)
        tanks = got
    except Exception as e:  # noqa: BLE001 — испорченная запись резервуара: отчёт без раздела, с причиной
        tanks, receipts, tanks_error = [], [], str(e) or type(e).__name__
    try:
        clock_events = clock_events_for(journal, shift.id)
    except Exception:  # noqa: BLE001 — отчёт важнее: без раздела, если таблицу не прочитать
        clock_events = []
    return ShiftReport(shift, end, counters, sales, summary.fuel_cash, summary.cashless, tech_liters,
                       tanks, receipts, summary if mv is not None else None, tanks_error, clock_events)


def _dt(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M") if iso else ""


def _sum(values):
    """Сумма колонки; `None`, если хоть одно значение неизвестно."""
    return None if any(v is None for v in values) else sum(values, ZERO)


def _counter_sum(rows: list[CounterRow], label: str, kind: str = "") -> Row:
    cols = [_sum([getattr(c, a) for c in rows]) for a in ("start", "end", "by_counter", "by_program", "diff")]
    return Row([label, ""] + cols + [""], kind=kind)


def _counters_sections(r: ShiftReport) -> list:
    """Счётчики по продуктам: строка-группа, пистолеты, «Итого <продукт>»; внизу «ИТОГО»."""
    fuels = list(dict.fromkeys(c.fuel for c in r.counters))
    rows: list[Row] = []
    for fuel in fuels:
        part = [c for c in r.counters if c.fuel == fuel]
        rows.append(Row([fuel] + [None] * 7, kind=GROUP))
        rows += [Row([c.pump, c.nozzle, c.start, c.end, c.by_counter, c.by_program, c.diff,
                      c.verdict if c.bad else ""], alarm=c.bad) for c in part]
        rows.append(_counter_sum(part, f"Итого {fuel}", SUBTOTAL))
    table = Table([Col("ТРК", INT), Col("Пист.", INT), Col("Начало, л", LITERS), Col("Конец, л", LITERS),
                   Col("По счётчику, л", LITERS), Col("По программе, л", LITERS), Col("Разница, л", LITERS),
                   Col("Сверка")], rows, _counter_sum(r.counters, "ИТОГО", SUBTOTAL))
    return [Heading("Показания счётчиков раздаточных мест"), table]


def _basis_money(payments: dict, basis: str, amount: Decimal) -> tuple:
    """(наличные, безналичные) основания: техотпуск и неизвестное основание — пусто."""
    p = payments.get(basis)
    if p is None or p.get("tech"):
        return "", ""
    kind = p.get("kind")          # как в cash_summary: без «kind» — не наличные и не безнал
    return (amount, "") if kind == "cash" else (("", amount) if kind == "cashless" else ("", ""))


def _sales_row(payments: dict, basis: str, liters: Decimal, amount: Decimal, disc: Decimal) -> Row:
    cash, cashless = _basis_money(payments, basis, amount)
    return Row([basis, liters, cash, cashless, disc])


def _sales_sum(label: str, items: list[Row], kind: str) -> Row:
    def col(i):
        vals = [x.values[i] for x in items if x.values[i] != ""]
        return sum(vals, ZERO) if vals else ""
    return Row([label, col(1), col(2), col(3), col(4)], kind=kind)


def _sales_section(r: ShiftReport, payments: dict) -> list:
    """Реализация по продуктам и основаниям (нал / безнал по настройкам), «Общий итог» по основаниям."""
    rows: list[Row] = []
    by_basis: dict[str, list[Decimal]] = {}
    for fuel in sorted({f for f, _ in r.sales}):
        part = [_sales_row(payments, b, *v) for (f, b), v in sorted(r.sales.items()) if f == fuel]
        rows += [Row([fuel, None, None, None, None], kind=GROUP), *part, _sales_sum(f"Итого {fuel}", part, SUBTOTAL)]
    for (_, basis), (v, a, d) in r.sales.items():
        acc = by_basis.setdefault(basis, [ZERO, ZERO, ZERO])
        acc[0], acc[1], acc[2] = acc[0] + v, acc[1] + a, acc[2] + d
    total = [_sales_row(payments, b, *by_basis[b]) for b in sorted(by_basis)]
    rows += [Row(["Общий итог", None, None, None, None], kind=GROUP), *total]
    table = Table([Col("Основание"), Col("Литры", LITERS), Col("Наличные, ₽", MONEY), Col("Безналичные, ₽", MONEY),
                   Col("Скидка, ₽", MONEY)], rows, _sales_sum("ИТОГО", total, SUBTOTAL))
    return [Heading("Расшифровка реализации"), table]


_KG = Decimal("0.1")
_KEYS = ("start", "received", "sold", "calc", "fact", "diff")


def _tanks_section(r: ShiftReport) -> list:
    """Резервуарный парк одной таблицей: по резервуару — строка-группа и строки «Уровень, мм / Объём, л / Масса, кг»."""
    rows: list[Row] = []
    for t in r.tanks:
        c = t.cols
        end = c["fact"] if c["fact"].density is not None else c["calc"]
        end_t = c["fact"].temperature if c["fact"].temperature is not None else c["calc"].temperature
        rows += [Row([t.title] + [None] * 9, kind=GROUP),
                 Row(["Уровень, мм"] + [c[k].level_mm for k in _KEYS] + ["", "", c["water"].level_mm]),
                 Row(["Объём, л"] + [c[k].volume_l for k in _KEYS] + [end.density, end_t, c["water"].volume_l]),
                 Row(["Масса, кг"] + [c[k].mass_kg for k in _KEYS] + ["", "", ""])]
    num = [Col(cap, NUMBER) for cap in ("На начало", "Поступило", "Расход ТРК", "Расч. на конец", "Факт на конец",
                                        "Разница", "Плотн., кг/м³", "Темп., °C", "Вода")]
    return [Heading("Отчёт по резервуарному парку"), Table([Col("Показатель")] + num, rows)]


def _kg(liters: Decimal, density: Decimal | None) -> Decimal | None:
    return None if density is None else (liters * density / 1000).quantize(_KG, ROUND_HALF_UP)


def _receipts_section(r: ShiftReport) -> list:
    """Расшифровка поступлений ГСМ: по документу и принято; пусто — раздела нет."""
    if not r.fuel_receipts:
        return []
    rows = [Row([x.started_at, x.at, x.tank, x.doc_l, x.doc_density, x.doc_mass_kg, x.doc_temperature,
                 x.accepted_l, x.density, _kg(x.accepted_l, x.density), x.temperature]) for x in r.fuel_receipts]
    total = Row(["ИТОГО", "", "", _sum([x.values[3] for x in rows]), "", _sum([x.values[5] for x in rows]), "",
                 _sum([x.values[7] for x in rows]), "", _sum([x.values[9] for x in rows]), ""], kind=SUBTOTAL)
    cols = [Col("Начало", DATETIME), Col("Конец", DATETIME), Col("Рез.", INT), Col("Док. л", NUMBER),
            Col("Док. пл.", NUMBER), Col("Док. кг", NUMBER), Col("Док. °C", NUMBER), Col("Прин. л", NUMBER),
            Col("Прин. пл.", NUMBER), Col("Прин. кг", NUMBER), Col("Прин. °C", NUMBER)]
    return [Heading("Расшифровка поступлений ГСМ"), Table(cols, rows, total)]


def _clock_section(r: ShiftReport) -> list:
    """Красная надпись в начале отчёта, если за смену переводилось системное время (мягкий режим защиты)."""
    if not r.clock_events:
        return []
    rows = [Row([e.detected_at, e.text.capitalize(), f"{e.before_at} → {e.after_at}", e.span, e.user or "—"],
                alarm=True) for e in r.clock_events]
    return [Heading("ВНИМАНИЕ: за смену переводилось системное время"),
            Table([Col("Обнаружено"), Col("Что произошло"), Col("Было → стало"), Col("На сколько"), Col("Вошёл")],
                  rows)]


def shift_doc(r: ShiftReport, station: str, by: str = "", now: datetime | None = None,
              config: dict | None = None) -> Doc:
    """Сменный отчёт в общем виде `Doc` (HTML / PDF / Excel). `now` — время формирования (по умолчанию сейчас);
    `config` — настройки АЗС (основания оплаты для колонок нал / безнал)."""
    now = now or datetime.now()
    s = r.shift
    if r.tanks_error:
        tanks = [Heading("Отчёт по резервуарному парку"), Text([f"Резервуары: {r.tanks_error}"])]
    elif r.tanks:
        tanks = [*_tanks_section(r), *_receipts_section(r)]
    else:
        tanks = [Heading("Отчёт по резервуарному парку"), Text(["Резервуары не заданы"])]
    if r.cash is None:
        cash = Text([NO_CASH_TEXT])
    else:
        c = r.cash
        cash = Table([Col("Показатель"), Col("₽", MONEY)], [Row([t, v]) for t, v in (
            ("Принято по смене", c.accepted_from_prev), ("Выручка за ГСМ наличными", c.fuel_cash),
            ("Дополнительная выручка", c.extra), ("Внесено", c.cash_in), ("Итого выручка", c.revenue),
            ("Итого поступило", c.received), ("Инкассация", c.to_bank + c.to_office),
            ("К передаче по смене", c.to_next))])
    # шапка: АЗС, «Период: …» (в обычной строке диапазона), «Старший смены: …», кто сформировал
    head = head_lines(station, f"Период: {_dt(s.opened_at)} — {_dt(r.period_end)}",
                      f"Старший смены: {s.opened_by}", by, now)
    return Doc(f"Сменный отчёт № {s.number}", head, [
        *_clock_section(r),
        *_counters_sections(r),
        *_sales_section(r, (config or {}).get("payments") or {}),
        *tanks,
        Heading("Инкассация и наличные"), cash,
        Text(["Старший смены ____________", "Смену принял ____________"]),
    ], stem("Сменный отчёт", s, s, now), portrait=True, compact=True)
