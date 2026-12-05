"""Сессия: кто вошёл и что ему можно. Права читаются из базы при каждом обращении."""

from __future__ import annotations

from .journal import UserStore
from .model import DENIED, LOGIN, LOGIN_FAILED, LOGOUT, User
from .rights import BY_KEY, effective


class Session:
    def __init__(self, store: UserStore):
        self.store = store
        self._uid: int | None = None

    @property
    def user(self) -> User | None:
        if self._uid is None:
            return None
        u = self.store.get(self._uid)
        return None if u is None or u.deleted else u

    def _enter(self, uid: int) -> None:
        prev = self.user
        if prev is not None and prev.id != uid:
            self.store.log(prev, LOGOUT)
        before, self._uid = self._uid, uid
        try:
            self.store.log(self.store.get(uid), LOGIN)
        except BaseException:                       # не записали вход — сессия остаётся прежней
            self._uid = before
            raise

    def login(self, uid: int, password: str) -> bool:
        if self.store.verify(uid, password):
            self._enter(uid)
            return True
        self.store.log(self.store.get(uid), LOGIN_FAILED)
        return False

    def login_trusted(self, uid: int) -> None:
        """Вход без пароля — для демо и автопроверки."""
        self._enter(uid)

    def can(self, right: str) -> bool:
        u = self.user
        return u is not None and right in effective(u.kind, u.rights)

    def require(self, right: str, where: str = "") -> bool:
        if self.can(right):
            return True
        self.store.log(self.user, DENIED, f"{BY_KEY[right].title}: {where}")
        return False

    @property
    def full_name(self) -> str:
        u = self.user
        return u.full_name if u else ""

    @property
    def inn(self) -> str:
        u = self.user
        return u.inn if u else ""


def allowed(session: Session | None, right: str, where: str = "") -> bool:
    """Без сессии (старый режим) разрешено всё."""
    return session is None or session.require(right, where)
