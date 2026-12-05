"""Модель пользователей: пользователь, правимые поля карточки, событие журнала."""

from __future__ import annotations

from dataclasses import dataclass

from .rights import ADMIN

# события журнала пользователей
LOGIN, LOGIN_FAILED, LOGOUT, DENIED = "login", "login_failed", "logout", "denied"
USER_ADDED, USER_CHANGED, USER_DELETED = "user_added", "user_changed", "user_deleted"

EVENT_TITLES = {
    LOGIN: "Вход",
    LOGIN_FAILED: "Неверный пароль",
    LOGOUT: "Выход",
    DENIED: "Отказ в праве",
    USER_ADDED: "Пользователь добавлен",
    USER_CHANGED: "Пользователь изменён",
    USER_DELETED: "Пользователь удалён",
}


class UserError(Exception):
    """Текст ошибки для красной строки в окне."""


@dataclass
class User:
    id: int
    full_name: str
    kind: str
    rights: frozenset[str]
    inn: str = ""
    kassa_password: str = ""
    deleted: bool = False

    @property
    def is_admin(self) -> bool:
        return self.kind == ADMIN


@dataclass
class UserData:
    """Поля, которые правятся в карточке пользователя."""
    full_name: str
    kind: str
    rights: frozenset[str]
    inn: str = ""
    kassa_password: str = ""


@dataclass
class UserEvent:
    at: str
    user_id: int | None
    who: str
    event: str
    details: str
