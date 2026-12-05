"""Хранилище пользователей и журнал пользователей: таблицы users и user_events в общей базе журнала."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Callable

from ..controller import Journal
from . import passwords
from .model import USER_ADDED, USER_CHANGED, USER_DELETED, User, UserData, UserError, UserEvent
from .rights import ADMIN, BY_KEY, KINDS, can_edit, effective, grantable

_COLS = "id, full_name, kind, rights, inn, kassa_password, deleted"
_BUILTIN = UserData("Администратор", ADMIN, frozenset())
_ORDER = list(BY_KEY)


def _user(r: tuple) -> User:
    return User(id=r[0], full_name=r[1], kind=r[2], rights=frozenset(json.loads(r[3] or "[]")),
                inn=r[4] or "", kassa_password=r[5] or "", deleted=bool(r[6]))


def _norm(name: str) -> str:
    return name.strip().casefold()


def _digits(text: str) -> bool:
    return text.isascii() and text.isdigit()


class UserStore:
    def __init__(self, journal: Journal, clock_now: Callable[[], datetime] = datetime.now):
        self.db, self.lock, self._now = journal.db, journal.lock, clock_now
        with self.lock:
            self.db.execute("""CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT, full_name TEXT, login TEXT, kind TEXT, rights TEXT,
                pw_salt TEXT, pw_hash TEXT, kassa_password TEXT DEFAULT '', inn TEXT DEFAULT '',
                deleted INTEGER DEFAULT 0, created_at TEXT, changed_at TEXT)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS user_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, user_id INTEGER, who TEXT, event TEXT,
                details TEXT DEFAULT '')""")
            self.db.commit()
            empty = self.db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None
        if empty:                                   # встроенный администратор — только в пустой таблице
            self._insert(_BUILTIN, "0000")

    def _stamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    # --- чтение ---
    def active(self) -> list[User]:
        with self.lock:
            rows = self.db.execute(f"SELECT {_COLS} FROM users WHERE deleted = 0").fetchall()
        return sorted((_user(r) for r in rows), key=lambda u: u.full_name.casefold())

    def get(self, uid: int) -> User | None:
        with self.lock:
            r = self.db.execute(f"SELECT {_COLS} FROM users WHERE id = ?", (uid,)).fetchone()
        return _user(r) if r else None

    def verify(self, uid: int, password: str) -> bool:
        with self.lock:
            r = self.db.execute("SELECT pw_salt, pw_hash FROM users WHERE id = ? AND deleted = 0", (uid,)).fetchone()
        return bool(r) and passwords.check(password, r[0], r[1])

    # --- запись ---
    def _insert(self, data: UserData, password: str) -> int:
        salt, digest = passwords.make(password)
        now = self._stamp()
        rights = sorted(effective(data.kind, data.rights))
        name = data.full_name.strip()               # столбец login остаётся в старых базах: в нём тоже ФИО
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO users (full_name, login, kind, rights, pw_salt, pw_hash, kassa_password, inn, deleted,"
                " created_at, changed_at) VALUES (?,?,?,?,?,?,?,?,0,?,?)",
                (name, name, data.kind, json.dumps(rights), salt, digest,
                 data.kassa_password.strip(), data.inn.strip(), now, now))
            self.db.commit()
            return cur.lastrowid

    def _check_editor(self, editor: User | None, old: User | None, data: UserData) -> None:
        """Права редактора; editor=None — система, проверок нет."""
        if editor is None:
            return
        er = effective(editor.kind, editor.rights)
        if (old is not None and not can_edit(editor.kind, er, old.kind)) or not can_edit(editor.kind, er, data.kind):
            raise UserError("Нет права изменять этого пользователя")
        have = effective(old.kind, old.rights) if old else frozenset()      # уже выданное не мешает править
        for key in sorted(effective(data.kind, data.rights) - have - grantable(editor.kind, er), key=_ORDER.index):
            raise UserError("Нельзя выдать право: " + BY_KEY[key].title)

    def _check_fields(self, data: UserData, own_id: int | None) -> None:
        name = data.full_name.strip()
        if not name:
            raise UserError("Укажите ФИО")
        if any(u.id != own_id and _norm(u.full_name) == _norm(name) for u in self.active()):
            raise UserError(f"Пользователь «{name}» уже есть")
        inn = data.inn.strip()
        if inn and not (len(inn) == 12 and _digits(inn)):
            raise UserError("ИНН — 12 цифр")
        kp = data.kassa_password.strip()
        if kp and not _digits(kp):
            raise UserError("Пароль на кассе — только цифры")

    def _other_admins(self, uid: int) -> bool:
        return any(u.is_admin and u.id != uid for u in self.active())

    def add(self, editor: User | None, data: UserData, password: str, repeat: str) -> User:
        self._check_editor(editor, None, data)
        self._check_fields(data, None)
        if not passwords.valid(password):
            raise UserError("Пароль — только цифры")
        if password != repeat:
            raise UserError("Пароли не совпадают")
        user = self.get(self._insert(data, password))
        self.log(editor, USER_ADDED, f"{user.full_name}, {KINDS.get(user.kind, user.kind)}")
        return user

    def update(self, editor: User | None, uid: int, data: UserData) -> User:
        old = self.get(uid)
        if old is None or old.deleted:
            raise UserError("Пользователь не найден")
        self._check_editor(editor, old, data)
        self._check_fields(data, uid)
        if old.is_admin and data.kind != ADMIN and not self._other_admins(uid):
            raise UserError("Нельзя понизить последнего администратора")
        rights = effective(data.kind, data.rights)
        with self.lock:
            self.db.execute("UPDATE users SET full_name = ?, login = ?, kind = ?, rights = ?, kassa_password = ?,"
                            " inn = ?, changed_at = ? WHERE id = ?",
                            (data.full_name.strip(), data.full_name.strip(), data.kind, json.dumps(sorted(rights)),
                             data.kassa_password.strip(), data.inn.strip(), self._stamp(), uid))
            self.db.commit()
        new = self.get(uid)
        changes = self._diff(old, new)
        if changes:
            self.log(editor, USER_CHANGED, "; ".join(changes))
        return new

    @staticmethod
    def _diff(old: User, new: User) -> list[str]:
        out = []
        for title, a, b in (("ФИО", old.full_name, new.full_name),
                            ("тип", KINDS.get(old.kind, old.kind), KINDS.get(new.kind, new.kind)),
                            ("ИНН", old.inn, new.inn)):
            if a != b:
                out.append(f"{title}: {a or '—'} → {b or '—'}")
        if old.kassa_password != new.kassa_password:
            out.append("пароль на кассе изменён")
        plus = sorted(new.rights - old.rights, key=_ORDER.index)
        minus = sorted(old.rights - new.rights, key=_ORDER.index)
        if plus or minus:
            out.append("права: " + " ".join([f"+{k}" for k in plus] + [f"−{k}" for k in minus]))
        return out

    def delete(self, editor: User | None, uid: int) -> None:
        old = self.get(uid)
        if old is None or old.deleted:
            raise UserError("Пользователь не найден")
        if editor is not None and not can_edit(editor.kind, effective(editor.kind, editor.rights), old.kind):
            raise UserError("Нет права изменять этого пользователя")
        if old.is_admin and not self._other_admins(uid):
            raise UserError("Нельзя удалить последнего администратора")
        if editor is not None and editor.id == uid:
            raise UserError("Нельзя удалить себя")
        with self.lock:
            self.db.execute("UPDATE users SET deleted = 1, changed_at = ? WHERE id = ?", (self._stamp(), uid))
            self.db.commit()
        self.log(editor, USER_DELETED, old.full_name)

    # --- журнал ---
    def log(self, user: User | None, event: str, details: str = "") -> None:
        with self.lock:
            self.db.execute("INSERT INTO user_events (at, user_id, who, event, details) VALUES (?,?,?,?,?)",
                            (self._stamp(), user.id if user else None, user.full_name if user else "—", event, details))
            self.db.commit()

    def events(self, since: str, till: str) -> list[UserEvent]:
        with self.lock:
            rows = self.db.execute("SELECT at, user_id, who, event, details FROM user_events"
                                   " WHERE at >= ? AND at <= ? ORDER BY at, id", (since, till)).fetchall()
        return [UserEvent(r[0], r[1], r[2], r[3], r[4] or "") for r in rows]

    def last_login_id(self) -> int | None:
        with self.lock:
            r = self.db.execute("SELECT user_id FROM user_events WHERE event = ? AND user_id IS NOT NULL"
                                " ORDER BY id DESC LIMIT 1", ("login",)).fetchone()
        return r[0] if r else None
