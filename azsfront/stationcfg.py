"""Конфигурация АЗС в новом формате: топливо → резервуары → ТРК (пистолет → резервуар) → линии связи.

- `migrate` переводит старый файл (`lines[].nozzles` с маркой и ценой у каждого пистолета) в новый формат;
- `runtime` собирает из нового формата прежнюю картину «линия → пистолеты (адрес, ТРК, номер, марка, цена)»,
  которую читает `Station` — станция от формата файла не зависит;
- `check` — проверки перед сохранением: ошибки (мешают сохранить) и предупреждения.
Без Qt.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from azsfront.discounts.model import ALL_FUELS, parse_discount

UNITS = ["л", "кг", "м³", "кВт·ч"]
SUBJECTS = ["подакцизный товар", "товар", "услуга", "работа", "иной предмет расчёта"]
TAX_SYSTEMS = ["ОСН", "УСН доход", "УСН доход − расход", "ЕСХН", "ПСН"]
GAUGE_TYPES = [("math", "математический"), ("veeder_root", "Veeder-Root TLS"), ("sens", "Сенс"), ("struna", "Струна"),
               ("pmp", "ПМП")]
GAUGE_UNITS = [("metric", "литры, мм, °C"), ("us", "галлоны, дюймы, °F")]

NEW_TANK_CAPACITY = 10000           # ёмкость резервуара, созданного при переводе старого файла; остаток — None
TANK_NEW_KEYS = {"height_mm": 0, "dead_mm": 0, "dead_l": 0, "pipe_l": 0}
TECH_NAME = "технологический отпуск"
CASH_NAME = "наличные"
CASHBOX_PAGE = "cashbox"            # страница «Устройства → Касса»
CLOSE_TIMEOUT_MAX = 600             # предел срока «Закрывать без оператора» у основания, с
CASHIN_PAGE = "cashin"              # страница «Устройства → Купюроприёмник»


@dataclass
class Problem:
    page: str           # id страницы: fuel, tanks, pump:<n>, line:<i>, gauge:<i>, payment:<name>, requisites, control
    text: str
    field: str = ""     # поле для подсветки: price, tank …


def is_legacy(cfg: dict) -> bool:
    """Старый формат: у линий есть пистолеты с маркой и ценой, а раздела «Топливо» нет."""
    return "fuels" not in cfg and any("nozzles" in line for line in cfg.get("lines") or [])


def _dec(value) -> Decimal | None:
    try:
        d = Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _price2(value) -> str:
    d = _dec(value)
    return str(d.quantize(Decimal("0.01"))) if d is not None else str(value)


def default_subject(unit: str) -> str:
    return "услуга" if unit == "кВт·ч" else "подакцизный товар"


def migrate(cfg: dict) -> tuple[dict, list[str]]:
    """Новая копия конфига в новом формате + предупреждения. Исходный словарь не меняется."""
    out = copy.deepcopy(cfg)
    if not is_legacy(cfg):
        _migrate_receipts(out)
        return out, _migrate_pde(out)
    out, warns = _migrate_legacy(out)
    _migrate_receipts(out)
    return out, warns + _migrate_pde(out)


RECEIPT_MODES = ("fact",)           # «advance» (чек аванса) — следующим шагом кассы


def _migrate_receipts(out: dict) -> None:
    """Поля чека у оснований (касса, шаг 1): печатать чек, разрешить «Без чека», режим чека."""
    for p in (out.get("payments") or {}).values():
        if p is None:
            continue
        p.setdefault("receipt", not p.get("tech"))
        p.setdefault("allow_no_receipt", False)
        p.setdefault("receipt_mode", "fact")


def _migrate_legacy(out: dict) -> tuple[dict, list[str]]:
    warns: list[str] = []
    old_nozzles = [n for line in out.get("lines") or [] for n in line.get("nozzles") or []]

    # Топливо: марки по порядку появления; цена — первая ненулевая
    prices: dict[str, list[tuple[dict, str]]] = {}
    for n in old_nozzles:
        prices.setdefault(str(n["fuel"]), []).append((n, str(n.get("price", "0"))))
    fuels = []
    for no, (name, rows) in enumerate(prices.items(), start=1):
        nonzero = [p for _, p in rows if (_dec(p) or 0) > 0]
        price = _price2(nonzero[0] if nonzero else rows[0][1])
        if len({_dec(p) for _, p in rows}) > 1:
            lst = ", ".join(f"ТРК {n.get('pump', 1)} пист. {n.get('number', 1)}: {p}" for n, p in rows)
            warns.append(f"«{name}»: у пистолетов разные цены ({lst}) — взята {price}")
        fuels.append({"no": no, "code": no, "name": name, "description": "", "unit": "л", "price": price,
                      "legal_entity": None, "tax_group": 1, "subject": default_subject("л"), "section": 1})

    # Резервуары: прежние сохраняются; явные ссылки пистолетов и марки без резервуара — новые
    tanks = out.get("tanks") or []
    numbers = {int(t["number"]) for t in tanks}

    def add_tank(number: int, fuel: str) -> None:
        # остаток неизвестен: без «since», volume None — tanks.py такой резервуар не показывает и не считает
        tanks.append({"number": number, "fuel": fuel, "capacity": NEW_TANK_CAPACITY, "volume": None})
        numbers.add(number)

    for n in old_nozzles:
        if n.get("tank") is not None and int(n["tank"]) not in numbers:
            add_tank(int(n["tank"]), str(n["fuel"]))
    for name in prices:
        if not any(t["fuel"] == name for t in tanks):
            add_tank(max(numbers, default=0) + 1, name)
    for t in tanks:
        for k, v in TANK_NEW_KEYS.items():
            t.setdefault(k, v)
    tank_fuel = {int(t["number"]): t["fuel"] for t in tanks}

    # ТРК и линии
    pumps: dict[int, dict] = {}
    for line in out.get("lines") or []:
        line_pumps: dict[int, dict] = {}
        for n in line.pop("nozzles", None) or []:
            pump, number, fuel = int(n.get("pump", 1)), int(n.get("number", 1)), str(n["fuel"])
            if n.get("tank") is not None:
                tank = int(n["tank"])
                if tank_fuel.get(tank) != fuel:
                    warns.append(f"ТРК {pump} пист. {number}: в резервуаре {tank} «{tank_fuel.get(tank)}», "
                                 f"а у пистолета была «{fuel}» — марка берётся из резервуара")
            else:
                same = [int(t["number"]) for t in tanks if t["fuel"] == fuel]
                tank = same[0]
                if len(same) > 1:
                    warns.append(f"ТРК {pump} пист. {number}: резервуаров «{fuel}» несколько "
                                 f"({', '.join(map(str, same))}) — выбран резервуар {tank}, проверьте")
            pumps.setdefault(pump, {"number": pump, "postpay": False, "nozzles": []})["nozzles"].append(
                {"number": number, "tank": tank, "forbidden": False})
            line_pumps.setdefault(pump, {"pump": pump, "addresses": {}})["addresses"][str(number)] = int(n["addr"])
        line["pumps"] = list(line_pumps.values())

    out["fuels"] = fuels
    out["tanks"] = tanks
    out["pumps"] = [pumps[k] for k in sorted(pumps)]
    out.setdefault("station_no", "")
    out.setdefault("legal_entities", [])
    out.setdefault("levelgauges", [])
    out["payments"], pay_warns = _migrate_payments(out.get("payments") or {})
    return out, warns + pay_warns


PDE_SIDE_MAX = 50                   # адрес раздаточного места на колонке — P21, 1–50


def valid_side(side) -> bool:
    """Адрес ТРК PDE: целое 1–50 (строка, дробь, True — нет: runtime и check судят одинаково)."""
    return isinstance(side, int) and not isinstance(side, bool) and 1 <= side <= PDE_SIDE_MAX


def _migrate_pde(cfg: dict) -> list[str]:
    """Линии PDE: прежние адреса пистолетов «сторона×10 + рукав» -> один адрес ТРК (сторона) `{"pump", "side"}`.

    Сторона — по первому пистолету ТРК; другая сторона у остальных или рукав ≠ номер пистолета — предупреждение
    (рукав теперь всегда = номер пистолета). Сторона вне 1–50 или уже занятая другой ТРК линии не угадывается:
    `side` не ставится (ТРК не собирается, check требует ввести адрес) — иначе дозы одной ТРК ушли бы на другую.
    Уже переведённые записи (есть `side`) не трогаются."""
    warns = []
    for line in cfg.get("lines") or []:
        if line.get("protocol") != "pde" or "nozzles" in line:
            continue
        name = line.get("name", "")
        used = {lp["side"]: lp.get("pump") for lp in line.get("pumps") or [] if valid_side(lp.get("side"))}
        for lp in line.get("pumps") or []:
            if "side" in lp:
                lp.pop("addresses", None)
                continue
            addresses = sorted(((int(k), int(v)) for k, v in (lp.pop("addresses", None) or {}).items()))
            if not addresses:
                continue                    # адреса не было — check потребует ввести адрес ТРК
            side = addresses[0][1] // 10
            lst = ", ".join(f"пист. {no} — {a}" for no, a in addresses)
            head = f"«{name}», ТРК {lp.get('pump')}: адреса PDE ({lst})"
            if not valid_side(side) or side in used:
                why = f"адрес {side} уже у ТРК {used[side]}" if side in used else "не «сторона×10 + рукав»"
                warns.append(f"{head} — {why}, адрес ТРК не определён — укажите адрес, как на колонке")
                continue
            lp["side"] = side
            used[side] = lp.get("pump")
            if any(a // 10 != side or a % 10 != no for no, a in addresses):
                warns.append(f"{head} не по схеме «сторона×10 + номер пистолета» — принят адрес ТРК {side} по первому "
                             f"пистолету, рукав = номер пистолета; проверьте адрес на колонке")
    return warns


def pde_addr(side, nozzle_number) -> int:
    """Адрес обмена для драйвера PDE: сторона (адрес ТРК) × 10 + рукав (= номер пистолета)."""
    return int(side) * 10 + int(nozzle_number)


def remap_codes(line: dict, mapping: dict) -> None:
    """Коды P24 (`pde_fuel_codes`, по адресу обмена) за сменой адреса ТРК или номера пистолета: {старый: новый}.

    Переносы применяются разом (обмен адресами двух ТРК не теряет коды)."""
    codes = line.get("pde_fuel_codes")
    moves = {int(a): int(b) for a, b in mapping.items() if int(a) != int(b)}
    if not codes or not moves:
        return
    out = {k: v for k, v in codes.items() if int(k) not in moves}
    out.update({str(moves[int(k)]): v for k, v in codes.items() if int(k) in moves})
    line["pde_fuel_codes"] = out


def side_moves(cfg: dict, before: dict, after: dict) -> dict:
    """{старый адрес обмена: новый} по адресам ТРК до и после ({ТРК: сторона}) для пистолетов этих ТРК."""
    pumps = {p.get("number"): p for p in cfg.get("pumps") or []}
    moves = {}
    for no, old in before.items():
        new = after.get(no)
        if valid_side(old) and valid_side(new) and old != new:
            for n in (pumps.get(no) or {}).get("nozzles") or []:
                moves[pde_addr(old, n.get("number") or 0)] = pde_addr(new, n.get("number") or 0)
    return moves


def _guess_kind(name: str, short: str) -> str:
    return "cashless" if short == "Б/Н" or "карт" in name.lower() else "cash"


def _migrate_payments(payments: dict) -> tuple[dict, list[str]]:
    """Основания оплаты: недостающие поля нового формата; тех. отпуск и «по умолчанию» — как в bases.load_bases."""
    out = {name: dict(p or {}) for name, p in payments.items()}
    if not any(not p.get("tech") for p in out.values()):     # продавать не за что — наличные по умолчанию
        out = {CASH_NAME: {"short": "НАЛ", "kind": "cash", "fuel": True, "goods": True, "default": True}, **out}
    if not any(p.get("tech") for p in out.values()):
        out[TECH_NAME] = {"short": "ТЕХ", "tech": True, "close_confirm": "never"}
    if not any(p.get("default") for p in out.values()):
        next(p for p in out.values() if not p.get("tech"))["default"] = True
    warns = []
    for name, p in out.items():
        p.setdefault("short", name[:3].upper())
        p.setdefault("code", "")
        if "kind" not in p:
            p["kind"] = _guess_kind(name, p["short"])
            if not p.get("tech"):
                warns.append(f"Основание оплаты «{name}»: вид не был задан — принят "
                             f"«{'безналичный' if p['kind'] == 'cashless' else 'наличный'}», проверьте")
        p.setdefault("fuel", True)
        p.setdefault("goods", True)
    return out, warns


def runtime(cfg: dict) -> dict:
    """Копия конфига, где у каждой линии `nozzles` = [{addr, pump, number, fuel, price, tank, forbidden}].

    Старый формат и линии, уже собранные (есть `nozzles`), проходят без изменений — функция идемпотентна."""
    out = copy.deepcopy(cfg)
    pumps = {int(p["number"]): p for p in out.get("pumps") or []}
    tanks = {int(t["number"]): t for t in out.get("tanks") or []}
    fuels = {f["name"]: f for f in out.get("fuels") or []}
    for line in out.get("lines") or []:
        if "nozzles" in line:
            continue
        nozzles = []
        pde = line.get("protocol") == "pde"
        for lp in line.pop("pumps", None) or []:
            pump = pumps.get(int(lp["pump"]))
            addresses = lp.get("addresses") or {}
            side = lp.get("side") if pde else None
            if pde and "side" in lp and not valid_side(side):
                continue                    # кривой адрес ТРК не собирается (check — ошибка), не угадываем
            for nz in (pump or {}).get("nozzles") or []:
                if side is not None:        # PDE: адрес ТРК один, рукав = номер пистолета
                    addr = pde_addr(side, nz["number"])
                else:
                    addr = addresses.get(str(nz["number"]))
                if addr is None:
                    continue
                tank = tanks.get(nz.get("tank"))
                fuel = fuels.get(tank["fuel"]) if tank else None
                nozzles.append({"addr": int(addr), "pump": int(lp["pump"]), "number": int(nz["number"]),
                                "fuel": fuel["name"] if fuel else (tank or {}).get("fuel", ""),
                                "price": _price2(fuel["price"]) if fuel else "0.00", "tank": nz.get("tank"),
                                "forbidden": bool(nz.get("forbidden", False))})
        line["nozzles"] = nozzles
    return out


def parse_codes(text: str, line_name: str = "") -> dict:
    """«11=2, 12=1» -> {"11": 2, "12": 1}: код топлива рукава в колонке PDE (параметр P24)."""
    out = {}
    for part in text.replace(";", ",").split(","):
        if not part.strip():
            continue
        try:
            k, v = part.split("=")
            out[str(int(k))] = int(v)
        except ValueError:
            raise ValueError(f"«{line_name}»: коды топлива PDE — в виде «11=2, 12=1»") from None
    return out


def format_codes(codes: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in (codes or {}).items())


def price_warnings(cfg: dict) -> list[str]:
    """Предупреждения по собранному конфигу (`runtime`): повторы адресов и пистолетов, цены вне формата колонки."""
    warns = []
    seen = {}
    for line in cfg.get("lines", []):
        addrs = [n["addr"] for n in line["nozzles"]]
        if len(addrs) != len(set(addrs)):
            warns.append(f"«{line['name']}»: повторяются сетевые адреса рукавов")
        if line["protocol"] == "topaz20":
            dec = int(line.get("currency_decimals", 2))
            limit = Decimal(10 ** (4 - dec)) - Decimal(1).scaleb(-dec)
            for n in line["nozzles"]:
                if Decimal(n["price"]) > limit:
                    warns.append(f"«{line['name']}», ТРК {n['pump']} пист. {n['number']}: цена {n['price']} больше "
                                 f"{limit} — в формате цены колонки не поместится. Для цен от 100 ₽ — формат 3.1")
                if dec < 2 and Decimal(n["price"]) != Decimal(n["price"]).quantize(Decimal(1).scaleb(-dec)):
                    warns.append(f"«{line['name']}», ТРК {n['pump']} пист. {n['number']}: в формате "
                                 f"{4 - dec}.{dec} цена {n['price']} будет округлена")
        if line["protocol"] == "pde":
            dec = int(line.get("currency_decimals", 2))
            limit = Decimal(10 ** ((6 if line.get("pde_extended") else 4) - dec)) - Decimal(1).scaleb(-dec)
            for n in line["nozzles"]:
                if Decimal(n["price"]) > limit:
                    warns.append(f"«{line['name']}», ТРК {n['pump']} пист. {n['number']}: цена {n['price']} больше "
                                 f"{limit} — колонка её не примет. Для цен от 100 ₽ — 1 знак цены")
            for k in line.get("pde_fuel_codes") or {}:
                if int(k) not in set(addrs):
                    warns.append(f"«{line['name']}»: код топлива P24 задан для адреса {k}, а пистолета с таким адресом "
                                 f"(адрес ТРК × 10 + рукав) на линии нет — проверьте «Параметры протокола»")
        for n in line["nozzles"]:
            key = (n["pump"], n["number"])
            if key in seen:
                warns.append(f"ТРК {key[0]} пист. {key[1]} указан дважды")
            seen[key] = True
    return warns


def _dups(values) -> set:
    return {v for v, c in Counter(values).items() if c > 1}


def _int(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _check_tank_level(t: dict, err) -> None:
    """Градуировка и порог воды резервуара (только ошибки; предупреждения градуировки сюда не идут)."""
    from .levels import calibration
    no = t.get("number")
    cal = t.get("calibration")
    if cal:
        try:
            points = calibration.points_from_config((cal or {}).get("points") or [])
            errs = [r for r in calibration.check(points, _dec(t.get("capacity")), _dec(t.get("height_mm")))
                    if r.kind == "error"] if points else []
        except (TypeError, ValueError, InvalidOperation, ArithmeticError, AttributeError, LookupError):
            errs = [None]
        if errs:
            text = errs[0].text if errs[0] else "таблица не читается"
            err("tanks", f"Резервуар {no}: градуировка — {text}", "calibration")
    if t.get("water_alarm_mm") is not None:
        water = _dec(t["water_alarm_mm"])
        if water is None or water < 0:
            err("tanks", f"Резервуар {no}: порог воды — число не меньше 0", "water_alarm_mm")


def _check_poscenter(pc: dict, err) -> None:
    """Параметры драйвера кассы Посцентр (спецификация шага 2, §7)."""
    from .kassa.poscenter import BAUD_CODES, DEFAULTS
    pc = {**DEFAULTS, **pc}
    if pc["connection"] not in ("com", "tcp"):
        err("Подключение кассы — COM или TCP", "connection")
    elif pc["connection"] == "com":
        port = _int(pc["com_port"])
        if port is None or not 1 <= port <= 255:
            err("COM-порт — от 1 до 255", "com_port")
        if _int(pc["baudrate"]) not in BAUD_CODES:
            err(f"Скорость {pc['baudrate']} не поддерживается кассой", "baudrate")
    else:
        if not str(pc["ip"] or "").strip():
            err("Укажите IP-адрес кассы", "ip")
        port = _int(pc["tcp_port"])
        if port is None or not 1 <= port <= 65535:
            err("TCP-порт — от 1 до 65535", "tcp_port")
    pw = _int(pc["password"])
    if pw is None or not 0 <= pw <= 99_999_999:
        err("Пароль кассы — число до 8 цифр", "password")
    summ = _int(pc["cashless_summ"])
    if summ is None or not 2 <= summ <= 13:
        err("Тип оплаты для безнала — от 2 до 13", "cashless_summ")


def _check_atol(a: dict, err) -> None:
    """Параметры драйвера кассы АТОЛ 10."""
    from .kassa.atol import DEFAULTS
    a = {**DEFAULTS, **a}
    if a["connection"] not in ("com", "tcp", "usb"):
        err("Подключение кассы — COM, TCP или USB", "connection")
    elif a["connection"] == "com":
        port = _int(a["com_port"])
        if port is None or not 1 <= port <= 255:
            err("COM-порт — от 1 до 255", "com_port")
    elif a["connection"] == "tcp":
        if not str(a["ip"] or "").strip():
            err("Укажите IP-адрес кассы", "ip")
        port = _int(a["tcp_port"])
        if port is None or not 1 <= port <= 65535:
            err("TCP-порт — от 1 до 65535", "tcp_port")
    if _int(a["model"]) is None:
        err("Модель кассы — число (500 — определить автоматически)", "model")
    taxes = a["tax_types"]
    if not isinstance(taxes, dict) or not taxes:
        err("Ставки НДС по налоговым группам заданы неверно", "tax_types")


def _used_ports(cfg: dict) -> dict[str, str]:
    """COM-порты, занятые линиями ТРК, уровнемерами и кассой: {порт: кем занят}."""
    out = {}
    for group, title in (("lines", "линией"), ("levelgauges", "уровнемером")):
        for d in cfg.get(group) or []:
            if group == "lines" or d.get("type", "math") != "math":
                out[str(d.get("port", "")).strip().upper()] = f"{title} «{d.get('name', '')}»"
    kassa = cfg.get("kassa") or {}
    part = kassa.get(kassa.get("driver") or "") or {}
    if part.get("connection") == "com":
        out[f"COM{part.get('com_port')}"] = "кассой"
    return out


def _check_cashin(cfg: dict, err) -> None:
    """Купюроприёмник: порт, номиналы, предел, кассета."""
    from .cashin.base import DEFAULTS, DRIVER_NAMES
    c = {**DEFAULTS, **cfg["cash_acceptor"]}
    if c["driver"] not in DRIVER_NAMES:
        err(f"Неизвестный драйвер купюроприёмника «{c['driver']}»", "driver")
    port = str(c["port"] or "").strip()
    if not port:
        err("Укажите порт купюроприёмника", "port")
    elif port.upper().startswith("TCP://"):
        if not port.rpartition(":")[2].isdigit():
            err("Адрес купюроприёмника — в виде tcp://адрес:порт", "port")
    elif port.upper().startswith("COM") and port.upper() in _used_ports(cfg):
        err(f"Порт {port} уже занят {_used_ports(cfg)[port.upper()]}", "port")
    if _int(c["baudrate"]) not in (9600, 19200):
        err("Скорость купюроприёмника — 9600 или 19200", "baudrate")
    amounts = [_dec(x) for x in c["denominations"]] if isinstance(c["denominations"], list) else []
    if not amounts or any(a is None or a <= 0 for a in amounts):
        err("Выберите хотя бы одну купюру", "denominations")
    else:
        limit = _dec(c["max_amount"])
        if limit is None or limit < min(amounts):
            err(f"Предел суммы — не меньше наименьшей купюры ({min(amounts)} ₽)", "max_amount")
    capacity, warn = _int(c["cassette_capacity"]), _int(c["cassette_warn"])
    if capacity is None or capacity < 1:
        err("Ёмкость кассеты — от 1 купюры", "cassette_capacity")
    elif warn is None or not 1 <= warn <= capacity:
        err("Предупреждение о кассете — от 1 до её ёмкости", "cassette_warn")


def check(cfg: dict) -> tuple[list[Problem], list[str]]:
    """Проверки перед сохранением (спецификация §12): ошибки и предупреждения."""
    if is_legacy(cfg):
        cfg = migrate(cfg)[0]
    errors: list[Problem] = []
    warns: list[str] = []
    err = lambda page, text, field="": errors.append(Problem(page, text, field))  # noqa: E731

    # Реквизиты
    if not str(cfg.get("station") or "").strip():
        err("requisites", "Укажите название АЗС", "station")
    entities = cfg.get("legal_entities") or []
    for code in _dups(e.get("code") for e in entities):
        err("requisites", f"Код юрлица {code} повторяется", "code")
    entity_codes = {e.get("code") for e in entities}

    # Топливо
    fuels = cfg.get("fuels") or []
    for no in _dups(f.get("no") for f in fuels):
        err("fuel", f"№ топлива {no} повторяется", "no")
    for code in _dups(f.get("code") for f in fuels):
        err("fuel", f"Код топлива {code} повторяется", "code")
    for name in _dups(str(f.get("name", "")).strip() for f in fuels if str(f.get("name", "")).strip()):
        err("fuel", f"Марка «{name}» указана дважды", "name")
    for f in fuels:
        name = str(f.get("name", "")).strip()
        if not name:
            err("fuel", f"№ {f.get('no')}: не указана марка", "name")
            continue
        price = _dec(f.get("price"))
        if price is None or price <= 0:
            err("fuel", f"«{name}»: цена должна быть больше нуля", "price")
        if f.get("legal_entity") is not None and f["legal_entity"] not in entity_codes:
            err("fuel", f"«{name}»: нет юрлица с кодом {f['legal_entity']}", "legal_entity")
    fuel_names = {str(f.get("name", "")).strip() for f in fuels}

    # Резервуары
    tanks = cfg.get("tanks") or []
    for no in _dups(t.get("number") for t in tanks):
        err("tanks", f"Резервуар № {no} указан дважды", "number")
    for t in tanks:
        if not str(t.get("fuel", "")).strip():
            err("tanks", f"Резервуар {t.get('number')}: не указана марка", "fuel")
        elif t["fuel"] not in fuel_names:
            err("tanks", f"Резервуар {t.get('number')}: марки «{t['fuel']}» нет в «Топливе»", "fuel")
        _check_tank_level(t, err)
    tank_numbers = {t.get("number") for t in tanks}

    # ТРК
    pumps = cfg.get("pumps") or []
    for no in _dups(p.get("number") for p in pumps):
        err(f"pump:{no}", f"ТРК № {no} указана дважды", "number")
    for p in pumps:
        page = f"pump:{p.get('number')}"
        nozzles = p.get("nozzles") or []
        for no in _dups(n.get("number") for n in nozzles):
            err(page, f"ТРК {p.get('number')}: пистолет № {no} указан дважды", "number")
        for n in nozzles:
            if n.get("tank") not in tank_numbers:
                err(page, f"ТРК {p.get('number')} пист. {n.get('number')}: не выбран резервуар", "tank")
    pump_by_no = {p.get("number"): p for p in pumps}

    # Линии ТРК
    on_line: dict = {}
    for i, line in enumerate(cfg.get("lines") or []):
        page, name = f"line:{i}", line.get("name", f"Линия {i + 1}")
        addrs, sides = [], []
        for lp in line.get("pumps") or []:
            no = lp.get("pump")
            if no in on_line:
                err(page, f"ТРК {no} уже на линии «{on_line[no]}» — одна ТРК, одна линия", "pumps")
                continue
            on_line[no] = name
            if no not in pump_by_no:
                err(page, f"«{name}»: нет ТРК № {no}", "pumps")
                continue
            if line.get("protocol") == "pde":   # адрес ТРК (сторона) один на ТРК, рукав = номер пистолета
                side = lp.get("side")
                if not valid_side(side):
                    err(page, f"«{name}»: у ТРК {no} нет адреса ТРК (как на колонке: 1 … {PDE_SIDE_MAX})", "addr")
                else:
                    sides.append(side)
                for n in pump_by_no[no].get("nozzles") or []:
                    if not 1 <= int(n.get("number") or 0) <= 9:
                        err(page, f"«{name}»: ТРК {no} пист. {n.get('number')} — в PDE номер пистолета (рукав) "
                                  f"от 1 до 9", "addr")
                continue
            addresses = lp.get("addresses") or {}
            for n in pump_by_no[no].get("nozzles") or []:
                addr = addresses.get(str(n.get("number")))
                if addr is None:
                    err(page, f"«{name}»: у ТРК {no} пист. {n.get('number')} нет адреса", "addr")
                else:
                    addrs.append(addr)
        for addr in _dups(addrs):
            err(page, f"«{name}»: адрес {addr} у нескольких пистолетов", "addr")
        for side in sorted(_dups(sides)):
            err(page, f"«{name}»: адрес ТРК {side} у нескольких ТРК — у каждой колонки свой адрес", "addr")
    for p in pumps:
        if p.get("number") not in on_line:
            warns.append(f"ТРК {p.get('number')} не назначена ни на одну линию")

    # Уровнемеры
    on_gauge: dict = {}
    for i, g in enumerate(cfg.get("levelgauges") or []):
        if g.get("poll_s") is not None:
            poll = _dec(g["poll_s"])
            if poll is None or poll < 1:
                err(f"gauge:{i}", f"«{g.get('name', f'Уровнемер {i + 1}')}»: период опроса — не меньше 1 с",
                    "poll_s")
        for gt in g.get("tanks") or []:
            no = gt.get("tank")
            if no not in tank_numbers:
                err(f"gauge:{i}", f"«{g.get('name', f'Уровнемер {i + 1}')}»: нет резервуара № {no}", "tanks")
                continue
            if no in on_gauge:
                err(f"gauge:{i}", f"Резервуар {no} уже на уровнемере «{on_gauge[no]}» — один резервуар, "
                                  f"один уровнемер", "tanks")
            else:
                on_gauge[no] = g.get("name", f"Уровнемер {i + 1}")
        for probe in _dups(gt.get("probe") for gt in g.get("tanks") or []):
            err(f"gauge:{i}", f"«{g.get('name', f'Уровнемер {i + 1}')}»: адрес зонда {probe} у нескольких "
                              f"резервуаров", "probe")

    # Основания оплаты
    payments = cfg.get("payments") or {}
    first = f"payment:{next(iter(payments), '')}"
    defaults = [n for n, p in payments.items() if (p or {}).get("default")]
    techs = [n for n, p in payments.items() if (p or {}).get("tech")]
    if not defaults:
        err(first, "Нет основания «по умолчанию»", "default")
    for n in defaults[1:]:
        err(f"payment:{n}", f"«{n}»: «по умолчанию» уже у «{defaults[0]}»", "default")
    if not techs:
        err(first, "Нет основания «технологический отпуск»", "tech")
    for n in techs[1:]:
        err(f"payment:{n}", f"«{n}»: «технологический отпуск» уже у «{techs[0]}»", "tech")
    for n in set(defaults) & set(techs):
        err(f"payment:{n}", f"«{n}»: «по умолчанию» и «технологический отпуск» несовместимы", "default")
    for n in defaults:
        if (payments[n] or {}).get("hidden") or (payments[n] or {}).get("blocked"):
            err(f"payment:{n}", f"«{n}»: основание по умолчанию не может быть скрытым или заблокированным",
                "default")
    if payments and not any(not (p or {}).get("tech") and not (p or {}).get("hidden") and not (p or {}).get("blocked")
                            for p in payments.values()):
        err(first, "Нужно хотя бы одно основание (кроме технологического отпуска), доступное оператору: "
                   "не скрытое и не заблокированное", "hidden")
    for n, p in payments.items():
        mode = (p or {}).get("receipt_mode", "fact")
        if mode not in RECEIPT_MODES:
            err(f"payment:{n}", "режим «аванс» будет в следующем шаге кассы" if mode == "advance"
                else f"«{n}»: неизвестный режим чека «{mode}»", "receipt_mode")
        wait = (p or {}).get("close_timeout")
        if wait is not None and (isinstance(wait, bool) or not isinstance(wait, int)
                                 or not 0 <= wait <= CLOSE_TIMEOUT_MAX):
            err(f"payment:{n}", f"«{n}»: срок «Закрывать без оператора» — целое число от 0 до {CLOSE_TIMEOUT_MAX} с",
                "close_timeout")

    # Скидки
    raw_discounts = cfg.get("discounts") or []
    if not isinstance(raw_discounts, list):
        err("discounts", "Скидки заданы неверно (ожидается список)", "discounts")
        raw_discounts = []
    seen_codes: set = set()
    for raw in raw_discounts:
        code = raw.get("code") if isinstance(raw, dict) else None
        int_code = isinstance(code, int) and not isinstance(code, bool)
        page = f"discount:{code}" if int_code else "discounts"
        label = code if int_code else (f"«{code}»" if isinstance(raw, dict) else "?")
        if not int_code:
            err(page, f"Скидка {label}: код должен быть целым числом" if isinstance(raw, dict)
                else "Скидка задана неверно", "code")
            continue
        if code in seen_codes:
            err(page, f"Скидка {code}: код повторяется", "code")
        seen_codes.add(code)
        try:
            d = parse_discount(raw)
        except ValueError as e:
            err(page, f"Скидка {code}: {e}", "steps")
            continue
        if not d.name.strip():
            err(page, f"Скидка {code}: не задано название", "name")
        for st in d.steps:
            if st.fuel != ALL_FUELS and st.fuel not in fuel_names:
                err(page, f"Скидка {code}: неизвестное топливо «{st.fuel}»", "steps")
    for n, p in payments.items():
        if not isinstance(p, dict):                 # пустое основание (null) — скидок нет, проверять нечего
            continue
        ids = p.get("discounts")
        ids = [] if ids is None else ids
        page = f"payment:{n}"
        if not isinstance(ids, list):
            err(page, f"Основание «{n}»: список скидок задан неверно", "discounts")
            continue
        if p.get("tech"):
            if ids:
                err(page, f"Основание «{n}»: скидки к технологическому отпуску не применяются", "discounts")
            continue
        codes = []
        for c in ids:
            if isinstance(c, bool) or not isinstance(c, int):
                err(page, f"Основание «{n}»: код скидки должен быть целым числом", "discounts")
                continue
            codes.append(c)
            if c not in seen_codes:
                err(page, f"Основание «{n}»: нет скидки с кодом {c}", "discounts")
        for c in _dups(codes):
            err(page, f"Основание «{n}»: скидка {c} указана дважды", "discounts")

    # Касса и кассир
    kassa = cfg.get("kassa") or {}
    ws = cfg.get("workstation") or {}
    if kassa.get("driver"):
        code = kassa.get("legal_entity")
        if code is None:
            err(CASHBOX_PAGE, "Выберите юрлицо кассы", "legal_entity")
        elif code not in entity_codes:
            err(CASHBOX_PAGE, f"Нет юрлица с кодом {code}", "legal_entity")
        if kassa.get("driver") == "poscenter":
            _check_poscenter(kassa.get("poscenter") or {}, lambda text, field: err(CASHBOX_PAGE, text, field))
        elif kassa.get("driver") == "atol":
            _check_atol(kassa.get("atol") or {}, lambda text, field: err(CASHBOX_PAGE, text, field))

    if (cfg.get("cash_acceptor") or {}).get("driver"):
        _check_cashin(cfg, lambda text, field: err(CASHIN_PAGE, text, field))

    # Смена
    shift = cfg.get("shift") or {}
    if "counter_tolerance" in shift:
        tol = _dec(shift["counter_tolerance"])
        if tol is None or tol < 0:
            err("control", "Допуск расхождения счётчиков — число не меньше нуля", "counter_tolerance")
    if "reports_dir" in shift and not str(shift["reports_dir"] or "").strip():
        err("control", "Укажите папку отчётов", "reports_dir")

    if not errors:                  # формат цены — по собранной картине, она строится только из целого конфига
        warns += price_warnings(runtime(cfg))
    return errors, warns


def write_config(path, cfg: dict) -> None:
    """Записать конфиг: копия прежнего `config.<время>.bak.json`, затем `.tmp` рядом и атомарная подмена.

    Ошибка записи — `OSError` наружу (временный файл убирается)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        if path.exists():
            shutil.copy2(path, path.with_name(f"config.{datetime.now():%Y%m%d_%H%M%S}.bak.json"))
        with open(tmp, "w", encoding="utf-8") as f:         # сначала рядом, потом атомарная подмена
            f.write(json.dumps(cfg, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
