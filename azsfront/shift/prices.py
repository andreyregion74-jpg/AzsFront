"""Цены ГСМ при закрытой смене: проверка и план, запись конфига, строки журнала, рассылка на ТРК (спецификация §10)."""

from __future__ import annotations

import copy
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ..controller import Station
from ..protocols.common import ProtocolError, Rejected, State
from ..stationcfg import check, price_warnings, runtime, write_config

CLOSED_ONLY = "Цены меняются при закрытой смене"
BAD_PRICE = "Цена — число больше нуля, например 61,50"      # как у карточки топлива
_SENT_ALL = "Цены разосланы на ТРК"


def _comma(price: Decimal) -> str:
    return str(price.quantize(Decimal("0.01"))).replace(".", ",")


def plan_prices(cfg: dict, new: dict[str, Decimal]) -> tuple[dict, list[str], list[str]]:
    """(копия конфига с новыми ценами, строки «АИ-92: 61,50 → 62,00» только по изменённым, ошибки).

    Предупреждения формата цены ТРК — `warnings_for(копия)`; `cfg` не меняется."""
    out = copy.deepcopy(cfg)
    changes: list[str] = []
    errors: list[str] = []
    for fuel in out.get("fuels") or []:
        name = fuel.get("name")
        if name not in new:
            continue
        try:
            price = Decimal(new[name])
            ok = price.is_finite() and price > 0 and price.as_tuple().exponent >= -2    # копейки не округляются
            price = price.quantize(Decimal("0.01")) if ok else None
        except ArithmeticError:                     # огромное число: quantize — InvalidOperation
            price = None
        if price is None:
            errors.append(f"«{name}»: {BAD_PRICE}")
            continue
        try:
            old = Decimal(str(fuel.get("price")).replace(",", ".")).quantize(Decimal("0.01"))
        except ArithmeticError:
            old = None
        if old == price:
            continue
        changes.append(f"{name}: {_comma(old) if old is not None else '?'} → {_comma(price)}")
        fuel["price"] = str(price)
    if not errors:
        errors.extend(p.text for p in check(out)[0])
    return out, changes, errors


def warnings_for(cfg: dict) -> list[str]:
    """Предупреждения формата цены ТРК (`price_warnings`) по конфигу с новыми ценами."""
    return price_warnings(runtime(cfg))


def apply_prices(sj, cfg_path, cfg_new: dict, changes: list[tuple[str, Decimal, Decimal]], by: str,
                 is_open: bool) -> list[int]:
    """Записать конфиг и строки `price_changes` (sent пустой). Открытая смена — `ValueError(CLOSED_ONLY)`."""
    if is_open:
        raise ValueError(CLOSED_ONLY)
    write_config(Path(cfg_path), cfg_new)
    at = datetime.now().isoformat(timespec="seconds")
    return [sj.add_price_change(at, fuel, old, new, by, {"ok": [], "failed": []}) for fuel, old, new in changes]


def broadcast(station: Station, fuels: set[str]) -> tuple[list[str], list[str]]:
    """Разослать цены (уже стоят в `nz.price`) на пистолеты этих марок: (дошло, не дошло с причиной)."""
    ok: list[str] = []
    failed: list[str] = []
    for nz in station.nozzles:
        if nz.fuel not in fuels:
            continue
        label = f"ТРК {nz.pump} пист. {nz.number}"
        if nz.status.state == State.OFFLINE:
            failed.append(f"{label} (нет связи)")
            continue
        try:
            station.set_price(nz, nz.price)
        except (Rejected, ProtocolError, OSError) as e:
            failed.append(f"{label} ({e})")
        else:
            ok.append(label)
    return ok, failed


def sent_text(ok: list[str], failed: list[str]) -> str:
    if not failed:
        return _SENT_ALL
    return "Не дошло: " + ", ".join(failed) + " — цена уйдёт с первым заказом"
