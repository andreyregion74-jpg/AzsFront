"""Модель строки поста: что показать оператору. Без Qt — окно только рисует результат."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from ..bases import Basis
from ..controller import Nozzle, Station, paid_of
from ..fmt import _fmt, fmt_liters, fmt_money, fmt_number  # noqa: F401 — окна берут формат отсюда
from ..protocols.common import PresetKind, State, money


class PostColor(str, Enum):
    IDLE = "idle"              # бирюзовый — ожидание
    NOZZLE_UP = "nozzle_up"    # жёлтый — снят пистолет
    DOSE_SET = "dose_set"      # светло-оранжевый — доза установлена
    DOSE_UP = "dose_up"        # жёлтый — заказ, пистолет снят (как «снят пистолет»)
    WRONG_FUEL = "wrong_fuel"  # красный — заказ, а снят пистолет другого топлива
    FUELING = "fueling"        # зелёный — отпуск
    UNDERFILL = "underfill"    # фиолетовый — доза не долита
    BLOCKED = "blocked"        # пурпурный — заблокирована
    OFFLINE = "offline"        # чёрный — нет связи
    DISABLED = "disabled"      # серый — отключена
    FAULT = "fault"            # красный — неисправна


HELD_TEXT = "заказ не отправлен — «Пуск»"   # заказ принят программой, колонке ещё не передан

# 9 состояний ТРК из спецификации экрана (заливка строки, бейдж). Состояний модели больше — сводятся так:
# заказ задан (пистолет снят или нет) -> «Готов к пуску»; снят пистолет не того топлива и неисправность -> «Авария».
TRK_STATE_OF: dict[PostColor, str] = {
    PostColor.IDLE: "free", PostColor.NOZZLE_UP: "gun", PostColor.DOSE_SET: "ready", PostColor.DOSE_UP: "ready",
    PostColor.WRONG_FUEL: "alarm", PostColor.FUELING: "fill", PostColor.UNDERFILL: "underfill",
    PostColor.BLOCKED: "locked", PostColor.OFFLINE: "nosignal", PostColor.DISABLED: "disabled",
    PostColor.FAULT: "alarm",
}
BADGES: dict[str, str] = {
    "free": "Свободен", "ready": "Готов к пуску", "fill": "Налив", "gun": "Пистолет снят", "underfill": "Недолив",
    "alarm": "Авария", "nosignal": "Нет связи", "locked": "Заблокирована", "disabled": "Отключена",
}


def trk_state(color: PostColor) -> str:
    return TRK_STATE_OF[color]


@dataclass
class PostView:
    pump: int
    color: PostColor
    order: str = ""
    fuel: str = ""
    liters: str = ""
    amount: str = ""
    icon: str = ""
    problem: str = ""
    fuel_bold: bool = False
    live: bool = False
    receipt_wait: bool = False      # налив закрыт, ждёт выбора ЧЕК / БЕЗ ЧЕКА
    unpaid: bool = False            # постоплата налита, ждёт «Расчёт»
    unpaid_amount: str = ""         # её сумма, как на экране


def _whole(x: Decimal) -> str:
    """Целое без хвоста («1 000»), дробное — с запятой."""
    x = Decimal(x)
    return _fmt(x, 0) if x == x.to_integral_value() else _fmt(x.normalize(), 2).rstrip("0").rstrip(",")


def _order_text(nz: Nozzle) -> str:
    o = nz.order
    if o is None:
        return ""
    if o.kind == PresetKind.MONEY:
        return f"{_whole(o.value)} ₽"
    if o.kind == PresetKind.VOLUME:
        return f"{_whole(o.value)} л"
    return "полный"


def _amount_of(nz: Nozzle) -> Decimal:
    st = nz.status
    if st.amount is not None:
        return Decimal(st.amount)
    if st.price is not None:
        price = st.price
    else:                                   # как Station.finish: колонка без цены — цена заказа (со скидкой)
        price = nz.order.price if nz.order is not None and nz.order.price else nz.price
    return money(st.volume * price)


def underfill_calc(nz: Nozzle) -> tuple[Decimal, Decimal]:
    """Недолив: (сколько литров не долито, сколько вернуть = предоплата − налитое)."""
    o, pf = nz.order, nz.pending_fill
    price = o.price or nz.price
    if pf is not None:                  # АЗТ, режим confirm_first: после «8» колонка в 0 л, итоги налива сохранены
        volume, amount = pf.volume, Decimal(pf.amount) if pf.amount else money(pf.volume * (pf.price or price))
    else:
        volume, amount = nz.status.volume, _amount_of(nz)
    if o.pricing is not None:               # скидка по факту налива — как в журнале и чеке
        try:
            amount = o.pricing.by_fact(volume, amount)[1]
        except Exception:                   # noqa: BLE001 — сумма колонки, как запишет налив
            pass
    if o.kind == PresetKind.VOLUME:
        short_l = Decimal(o.value) - volume
    else:
        short_l = (Decimal(o.value) - amount) / price if price else Decimal(0)
    paid = paid_of(o)                       # то же «оплачено», что у журнала
    if paid is None:                        # рубли без предоплаты (заказ не из окна); постоплата недолива не даёт
        paid = Decimal(o.value) if o.kind == PresetKind.MONEY else amount
    return max(Decimal(0), short_l), max(Decimal(0), paid - amount)


def underfill_refund(nz: Nozzle) -> Decimal:
    return underfill_calc(nz)[1]


def _underfill_text(nz: Nozzle) -> str:
    short_l, refund = underfill_calc(nz)
    text = f"вернуть клиенту {fmt_money(refund)} ₽ · недолив {fmt_liters(short_l)} л"
    return text if nz.close_left is None else f"закроется через {nz.close_left} с · {text}"   # конец строки обрезается


def _icon(order_nz: Nozzle | None, bases: list[Basis]) -> str:
    if order_nz is None or order_nz.order is None:
        return ""
    b = next((x for x in bases if x.name == order_nz.order.payment), None)
    if b is None:
        return "card"
    return "cash" if b.short == "НАЛ" else "card"


def _check_text(nozzles: list[Nozzle]) -> str:
    off = any(n.status.state == State.OFFLINE for n in nozzles)
    return "требует проверки · нет связи" if off else "требует проверки"


def offline_text(nozzles: list[Nozzle]) -> str:
    """«пист. 1, 3: нет связи» — какие пистолеты поста без связи; пусто — все отвечают."""
    off = [str(n.number) for n in nozzles if n.status.state == State.OFFLINE]
    return f"пист. {', '.join(off)}: нет связи" if off else ""


def tank_block_text(nozzles: list[Nozzle], blocked_tanks: set[int]) -> str:
    """«пист. 1: резервуар 1 заблокирован» — пистолеты поста с заблокированным резервуаром; пусто — таких нет."""
    parts = [f"пист. {n.number}: резервуар {n.tank} заблокирован"
             for n in nozzles if n.tank is not None and n.tank in blocked_tanks]
    return " · ".join(parts)


def post_view(pump: int, nozzles: list[Nozzle], blocked: bool, disabled: bool, bases: list[Basis],
              needs_check: bool = False, receipt_wait: bool = False, unpaid: Decimal | None = None) -> PostView:
    """receipt_wait — за прошлый налив ждёт выбора ЧЕК / БЕЗ ЧЕКА: в подсказке «ждёт чека».

    unpaid — сумма налива постоплаты, ждущего «Расчёт» (заказа на посту нет): плитка «Ждёт оплаты · … ₽».

    needs_check — пост после аварийного сброса заказа: заблокирован, подсказка «требует проверки».

    Связь: чёрный пост — когда без связи все пистолеты или пистолет с заказом (заказ не прячется за обычным
    состоянием других рукавов). Без связи только часть — пост по отвечающим рукавам, в подсказке «пист. N: нет связи»."""
    if unpaid is not None and not any(n.order is not None for n in nozzles):
        v = post_view(pump, nozzles, blocked, disabled, bases, needs_check, receipt_wait)
        v.unpaid, v.unpaid_amount = True, fmt_money(unpaid)
        v.problem = " · ".join(t for t in (f"Ждёт оплаты · {fmt_money(unpaid)} ₽", v.problem) if t)
        return v
    if receipt_wait:
        v = post_view(pump, nozzles, blocked, disabled, bases, needs_check)
        v.receipt_wait = True
        v.problem = " · ".join(t for t in ("ждёт чека", v.problem) if t)
        return v
    fuels = "/".join(dict.fromkeys(n.fuel for n in nozzles))
    ordered = next((n for n in nozzles if n.order is not None), None)
    up = next((n for n in nozzles if n.status.nozzle_up), None)
    shown = ordered or up                   # есть заказ — топливо заказа, а не снятого крана
    fuel = shown.fuel if shown is not None else fuels
    base = dict(pump=pump, fuel=fuel, fuel_bold=shown is not None)

    if disabled:
        return PostView(color=PostColor.DISABLED, **base)
    order = _order_text(ordered) if ordered else ""     # заказ виден на посту в любом состоянии
    if blocked:
        return PostView(color=PostColor.BLOCKED, icon="lock", order=order,
                        problem=_check_text(nozzles) if needs_check else "", **base)
    off = [n for n in nozzles if n.status.state == State.OFFLINE]
    if off and len(off) == len(nozzles):
        return PostView(color=PostColor.OFFLINE, icon="plug-x", problem="нет связи", order=order, **base)
    if off and ordered is not None and ordered in off:
        return PostView(color=PostColor.OFFLINE, icon="plug-x", problem=offline_text(nozzles), order=order, **base)
    if off:
        live = [n for n in nozzles if n not in off]
        v = post_view(pump, live, blocked, disabled, bases, needs_check)
        if not v.fuel_bold:
            v.fuel = fuels                  # в ожидании — все марки поста, и без связи тоже
        v.problem = " · ".join(t for t in (v.problem, offline_text(nozzles)) if t)
        v.icon = v.icon or "plug-x"
        return v
    fault = next((n for n in nozzles if n.status.state == State.ERROR), None)
    if fault is not None:
        return PostView(color=PostColor.FAULT, icon="alert", problem=fault.status.error or "неисправна",
                        order=order, **base)
    under = next((n for n in nozzles if n.awaiting and n.order is not None
                  and Station.underfilled(n, n.status)), None)
    if under is not None:
        return PostView(color=PostColor.UNDERFILL, icon="alert", problem=_underfill_text(under),
                        order=_order_text(under), liters=fmt_liters(under.status.volume),
                        amount=fmt_money(_amount_of(under)),
                        **dict(base, fuel=under.fuel, fuel_bold=True))
    fueling = next((n for n in nozzles if n.status.state == State.FUELING), None)
    if fueling is not None:
        return PostView(color=PostColor.FUELING, live=True, icon=_icon(fueling, bases),
                        order=_order_text(fueling), liters=fmt_liters(fueling.status.volume),
                        amount="= " + fmt_money(_amount_of(fueling)),
                        **dict(base, fuel=fueling.fuel, fuel_bold=True))
    authorized = next((n for n in nozzles if n.status.state == State.AUTHORIZED), None)
    if ordered is not None or authorized is not None:
        n = ordered or authorized
        if up is not None and up.fuel != n.fuel:     # снят пистолет не того топлива: «Пуск» не даётся
            return PostView(color=PostColor.WRONG_FUEL, icon="alert", order=_order_text(n),
                            problem=f"⚠ снят {up.fuel}, заказ {n.fuel}", **base)
        if n.order is not None and n.order.held and n.status.state != State.AUTHORIZED:
            # заказ только в программе, на колонку не ушёл (ждёт «Пуск»): цвет «Готов к пуску» — лишь когда
            # колонка приняла дозу: оператор видит по цвету, что ТРК взяла заказ
            if up is not None:
                return PostView(color=PostColor.NOZZLE_UP, icon=_icon(n, bases), order=_order_text(n),
                                problem=HELD_TEXT, **base)
            return PostView(color=PostColor.IDLE, icon=_icon(n, bases), order=_order_text(n),
                            problem=HELD_TEXT, **base)
        if up is not None:                  # клиент снял пистолет: ждёт «Пуск» или вот-вот начнётся налив
            return PostView(color=PostColor.DOSE_UP, icon=_icon(n, bases), order=_order_text(n),
                            problem="▲ ПИСТОЛЕТ СНЯТ" if up is n else f"▲ СНЯТ ПИСТ. {up.number}", **base)
        return PostView(color=PostColor.DOSE_SET, icon=_icon(n, bases), order=_order_text(n),
                        problem="▼ СНИМИТЕ ПИСТОЛЕТ", **base)
    if up is not None:
        return PostView(color=PostColor.NOZZLE_UP, problem=f"▲ СНЯТ ПИСТОЛЕТ {up.fuel}", **base)
    return PostView(color=PostColor.IDLE, **base)
