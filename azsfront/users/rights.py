"""Права пользователей: таблица прав, наборы по типам, кто кого правит."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

OPERATOR, MANAGER, ADMIN = "operator", "manager", "admin"
KINDS = {OPERATOR: "Оператор", MANAGER: "Менеджер", ADMIN: "Администратор"}


@dataclass(frozen=True)
class Right:
    key: str
    title: str
    group: str
    module: str | None = None      # модуль, с которым право начнёт действовать; None — действует сейчас


SYSTEM, FUEL, SHOP, CLIENTS = "Система", "ГСМ", "Магазин", "Клиенты и отчёты"

RIGHTS: list[Right] = [
    Right("users", "Пользователи", SYSTEM, None),
    Right("settings", "Параметры системы", SYSTEM, None),
    Right("user_log", "Журнал пользователей", SYSTEM, None),
    Right("update", "Обновление программы", SYSTEM, None),
    Right("data_fix", "Корректировка данных", SYSTEM, "Чёрный ящик"),
    Right("prices", "Цены ГСМ", FUEL, None),
    Right("tank_block", "Блокировка резервуаров", FUEL, None),
    Right("counters", "Счётчики ТРК", FUEL, "Смена"),
    Right("shop", "Управление магазином", SHOP, "Магазин"),
    Right("goods", "Справочник товаров и услуг", SHOP, "Магазин"),
    Right("composite", "Составные товары", SHOP, "Магазин"),
    Right("clients", "Карты и клиенты", CLIENTS, "Карты"),
    Right("suppliers", "Поставщики", CLIENTS, "Магазин"),
    Right("past_reports", "Отчёты за прошлые смены", CLIENTS, None),
]

BY_KEY: dict[str, Right] = {r.key: r for r in RIGHTS}
GROUPS: list[str] = list(dict.fromkeys(r.group for r in RIGHTS))

_ALL = frozenset(BY_KEY)

DEFAULTS: dict[str, frozenset[str]] = {
    OPERATOR: frozenset({"prices", "tank_block", "shop"}),
    MANAGER: frozenset({"users", "prices", "tank_block", "shop", "goods", "composite",
                        "clients", "suppliers", "past_reports"}),
    ADMIN: _ALL,
}


def effective(kind: str, rights: Iterable[str]) -> frozenset[str]:
    """Действующие права: администратор — все, остальные — только известные ключи."""
    if kind == ADMIN:
        return _ALL
    return frozenset(rights) & _ALL


def can_edit(editor_kind: str, editor_rights: frozenset[str], target_kind: str) -> bool:
    """Нужно право users; администратор правит всех, остальные — только операторов."""
    if "users" not in effective(editor_kind, editor_rights):
        return False
    return editor_kind == ADMIN or target_kind == OPERATOR


def grantable(editor_kind: str, editor_rights: frozenset[str]) -> frozenset[str]:
    """Какие права редактор может выдать: администратор — все, иначе свои."""
    return effective(editor_kind, editor_rights)


def deny_text(key: str) -> str:
    """«Нет права: цены ГСМ» — название с маленькой буквы."""
    title = BY_KEY[key].title if key in BY_KEY else key
    return "Нет права: " + title[:1].lower() + title[1:]
