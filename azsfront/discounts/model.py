"""Модель скидки и чтение скидок из config.json."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

KINDS = ("rub", "pct", "fix")
KIND_TITLES = {"rub": "₽ на литр", "pct": "%", "fix": "Фикс. цена"}
ALL_FUELS = "*"


@dataclass(frozen=True)
class Step:
    """Ступень скидки: для топлива (или «*» — всех), от скольких литров, вид и величина."""

    fuel: str
    start: Decimal
    kind: str
    value: Decimal


@dataclass(frozen=True)
class Discount:
    code: int
    name: str
    enabled: bool
    steps: tuple[Step, ...]


def _num(x, what: str) -> Decimal:
    try:
        v = Decimal(str(x).strip().replace(",", "."))
    except InvalidOperation:
        raise ValueError(f"{what}: «{x}» — не число") from None
    if not v.is_finite():
        raise ValueError(f"{what}: «{x}» — не число")
    return v


def _parse_step(s: dict) -> Step:
    if not isinstance(s, dict):
        raise ValueError("Ступень скидки задана неверно")
    kind = s.get("kind")
    if kind not in KINDS:
        raise ValueError(f"Вид скидки «{kind}» неизвестен")
    value = _num(s.get("value"), "Величина скидки")
    if value <= 0:
        raise ValueError("Величина скидки должна быть больше нуля")
    if kind == "pct" and value > 100:
        raise ValueError("Скидка в процентах не может быть больше 100")
    start = _num(s.get("from", 0), "Порог «от», л")
    if start < 0:
        raise ValueError("Порог «от» не может быть отрицательным")
    return Step(str(s.get("fuel", ALL_FUELS)), start, kind, value)


def parse_discount(d: dict) -> Discount:
    """Скидка из записи конфига; порча — ValueError с понятным текстом."""
    if not isinstance(d, dict):
        raise ValueError("Скидка задана неверно")
    code = d.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        raise ValueError(f"Код скидки «{code}» — не целое число")
    raw_steps = d.get("steps")
    if raw_steps is None:
        raw_steps = []
    if not isinstance(raw_steps, list):
        raise ValueError("Ступени скидки заданы неверно (ожидается список)")
    steps = tuple(_parse_step(s) for s in raw_steps)
    return Discount(code, str(d.get("name", "")), bool(d.get("enabled", True)), steps)


def load_discounts(config: dict) -> dict[int, Discount]:
    """Все читаемые скидки по коду; испорченные пропускаются (ошибку покажет проверка настроек)."""
    out: dict[int, Discount] = {}
    raw_list = config.get("discounts") if isinstance(config, dict) else None
    if not isinstance(raw_list, list):
        return out
    for raw in raw_list:
        try:
            d = parse_discount(raw)
        except ValueError:
            continue
        out.setdefault(d.code, d)
    return out


def basis_discounts(config: dict, basis_name: str) -> list[Discount]:
    """Скидки основания в его порядке: только существующие и включённые; у технологического — пусто."""
    payments = config.get("payments") if isinstance(config, dict) else None
    p = payments.get(basis_name) if isinstance(payments, dict) else None
    if not isinstance(p, dict) or p.get("tech"):
        return []
    codes = p.get("discounts")
    if not isinstance(codes, list):
        return []
    known = load_discounts(config)
    out: list[Discount] = []
    seen: set[int] = set()
    for c in codes:
        if isinstance(c, bool) or not isinstance(c, int) or c in seen:   # повтор кода — скидка один раз
            continue
        seen.add(c)
        if c in known and known[c].enabled:
            out.append(known[c])
    return out
