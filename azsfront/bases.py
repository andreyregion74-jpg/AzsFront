"""Основания оплаты и настройки рабочего места оператора (всё берётся из config.json)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

WS_DEFAULTS = {
    "start_mode": "confirm",
    "order_unit": "money",
    "liters_confirm": 150,
    "stale_minutes": 10,
    "quick_money": [500, 1000, 2000],
    "quick_liters": [10, 20, 40],
    "quick_accepted": [1000, 2000, 5000],
    "bloknot": "data/bloknot.txt",
    "fill_limit": 95,               # допустимое заполнение резервуара, % ёмкости
    "money_rounding": "down",       # округление дозы денежного заказа: "down" | "up" (в пользу клиента)
    "money_confirm": 5000,          # переспрашивать денежный заказ больше, ₽
    "pick_lifted_fuel": True,       # выбирать продукт снятого пистолета
    "cashier": "",                  # кассир в чеке без пользователей (старый режим session=None)
    "cashier_inn": "",              # его ИНН (12 цифр) или пусто
    "free_receipt": False,          # разрешить произвольный чек
    "beep_on_lift": True,           # короткий звуковой сигнал при снятии пистолета
}


@dataclass
class Basis:
    name: str
    short: str
    default: bool = False
    tech: bool = False
    close_confirm: str = "underfill"
    postpay: bool = False           # постоплата: расчёт после налива (у техотпуска всегда False)
    kind: str = "cash"              # "cash" | "cashless"
    hidden: bool = False            # скрытое: работает (внешний модуль, мобильное приложение), оператор его не видит
    blocked: bool = False           # заблокировано: не используется нигде, оператору не показывается

    @property
    def for_operator(self) -> bool:
        return not self.hidden and not self.blocked


def load_bases(config: dict) -> list[Basis]:
    bases = []
    for name, p in (config.get("payments") or {}).items():
        p = p or {}
        bases.append(Basis(
            name=name,
            short=p.get("short") or name[:3].upper(),
            default=bool(p.get("default", False)),
            tech=bool(p.get("tech", False)),
            close_confirm=p.get("close_confirm", "underfill"),
            postpay=bool(p.get("postpay", False)) and not p.get("tech", False),
            kind=p.get("kind", "cash"),
            hidden=bool(p.get("hidden", False)),
            blocked=bool(p.get("blocked", False)),
        ))
    if not any(b.tech for b in bases):
        bases.append(Basis("технологический отпуск", "ТЕХ", tech=True, close_confirm="never"))
    if not any(b.default for b in bases):
        bases[0].default = True
    return bases


def operator_bases(bases: list[Basis]) -> list[Basis]:
    """Основания, которые видит оператор (в порядке настройки): без скрытых и заблокированных. Пусто не бывает."""
    return [b for b in bases if b.for_operator] or list(bases)


def default_basis(bases: list[Basis]) -> Basis:
    """Основание по умолчанию; оно скрыто или заблокировано (настройка не прошла проверку) — первое видимое."""
    shown = operator_bases(bases)
    return next((b for b in shown if b.default), shown[0])


def cashless_names(bases: list[Basis]) -> set[str]:
    return {b.name for b in bases if b.kind == "cashless" and not b.tech}


def tech_basis(bases: list[Basis]) -> Basis:
    return next(b for b in bases if b.tech)


def ws_settings(config: dict) -> dict:
    return {**WS_DEFAULTS, **(config.get("workstation") or {})}


SHIFT_DEFAULTS = {"counter_tolerance": "0.1", "cash_required": True, "reports_dir": "data/reports"}


DIAG_DEFAULTS = {"exchange_log": False, "backup": False, "backup_keep": 10}


def diag_settings(config: dict) -> dict:
    """Диагностика (раздел `diagnostics`): подробный журнал обмена, автоматические резервные копии, сколько копий хранить."""
    out = {**DIAG_DEFAULTS, **(config.get("diagnostics") or {})}
    out["exchange_log"], out["backup"] = bool(out["exchange_log"]), bool(out["backup"])
    try:
        out["backup_keep"] = min(100, max(1, int(out["backup_keep"])))
    except (TypeError, ValueError):
        out["backup_keep"] = DIAG_DEFAULTS["backup_keep"]
    return out


def shift_settings(config: dict) -> dict:
    """Настройки смены (раздел `shift`): допуск счётчиков — Decimal, л."""
    out = {**SHIFT_DEFAULTS, **(config.get("shift") or {})}
    try:
        out["counter_tolerance"] = Decimal(str(out["counter_tolerance"]).replace(",", "."))
    except InvalidOperation:
        out["counter_tolerance"] = Decimal(SHIFT_DEFAULTS["counter_tolerance"])
    out["cash_required"] = bool(out["cash_required"])
    return out
