"""UserStore: пользователи и журнал пользователей в общей базе."""

from __future__ import annotations

import os
import unittest
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from azsfront.controller import Journal
from azsfront.users.journal import UserStore
from azsfront.users.model import LOGIN, UserData, UserError
from azsfront.users.rights import ADMIN, DEFAULTS, MANAGER, OPERATOR

NOW = [datetime(2026, 10, 22, 10, 0, 0)]


def clock() -> datetime:
    return NOW[0]


def ivanov(name: str = "Иванов И. И.", **kw) -> UserData:
    base = dict(full_name=name, kind=OPERATOR, rights=DEFAULTS[OPERATOR], inn="740000000000")
    base.update(kw)
    return UserData(**base)


class UserStoreTest(unittest.TestCase):
    def setUp(self):
        NOW[0] = datetime(2026, 10, 22, 10, 0, 0)
        self.journal = Journal(":memory:")
        self.addCleanup(self.journal.db.close)
        self.store = UserStore(self.journal, clock)
        self.admin = self.store.active()[0]

    def raises(self, text, fn, *a):
        with self.assertRaises(UserError) as cm:
            fn(*a)
        self.assertEqual(str(cm.exception), text)

    def test_builtin_admin(self):
        users = self.store.active()
        self.assertEqual([u.full_name for u in users], ["Администратор"])
        self.assertEqual(users[0].full_name, "Администратор")
        self.assertTrue(users[0].is_admin)
        self.assertTrue(self.store.verify(users[0].id, "0000"))
        UserStore(self.journal, clock)
        self.assertEqual(len(self.store.active()), 1)
        second = self.store.add(self.admin, ivanov("Босс Б. Б.", kind=ADMIN), "1", "1")
        self.store.delete(second, self.admin.id)
        self.assertEqual([u.full_name for u in UserStore(self.journal, clock).active()], ["Босс Б. Б."])

    def test_add_and_verify(self):
        u = self.store.add(self.admin, ivanov(), "12", "12")
        self.assertTrue(self.store.verify(u.id, "12"))
        self.assertFalse(self.store.verify(u.id, "21"))
        with self.journal.lock:
            rows = self.journal.db.execute("SELECT * FROM users").fetchall()
        for row in rows:
            self.assertNotIn("12", [c for c in row if isinstance(c, str)])

    def test_full_name_unique(self):
        first = self.store.add(self.admin, ivanov(), "1", "1")
        self.raises("Пользователь «ИВАНОВ и. и.» уже есть", self.store.add, self.admin, ivanov(" ИВАНОВ и. и. "), "1", "1")
        self.raises("Пользователь «администратор» уже есть", self.store.add, self.admin, ivanov("администратор"), "1", "1")
        other = self.store.add(self.admin, ivanov("Петров П. П."), "1", "1")
        self.raises("Пользователь «иванов и. и.» уже есть", self.store.update, self.admin, other.id,
                    ivanov("иванов и. и."))
        self.store.update(self.admin, first.id, ivanov(inn="740000000001"))        # себя же — не дубль
        self.store.delete(self.admin, first.id)
        self.store.add(self.admin, ivanov(" ИВАНОВ и. и. "), "1", "1")              # ФИО удалённого можно занять

    def test_login_column_holds_full_name(self):
        u = self.store.add(self.admin, ivanov(" Иванов И. И. "), "1", "1")
        with self.journal.lock:
            logins = dict(self.journal.db.execute("SELECT id, login FROM users").fetchall())
        self.assertEqual(logins[u.id], "Иванов И. И.")
        self.assertEqual(logins[self.admin.id], "Администратор")

    def test_field_errors(self):
        before = self.store.active()
        a = self.admin
        self.raises("Укажите ФИО", self.store.add, a, ivanov(full_name=" "), "1", "1")
        self.raises("ИНН — 12 цифр", self.store.add, a, ivanov(inn="123"), "1", "1")
        self.raises("Пароль на кассе — только цифры", self.store.add, a, ivanov(kassa_password="12a"), "1", "1")
        self.raises("Пароль — только цифры", self.store.add, a, ivanov(), "", "")
        self.raises("Пароль — только цифры", self.store.add, a, ivanov(), "1a", "1a")
        self.raises("Пароли не совпадают", self.store.add, a, ivanov(), "1", "2")
        self.assertEqual(self.store.active(), before)

    def test_manager_limits(self):
        manager = self.store.add(self.admin, ivanov("Менеджер М. М.", kind=MANAGER, rights=DEFAULTS[MANAGER]), "1", "1")
        op = self.store.add(manager, ivanov("Оператор О. О."), "1", "1")
        self.raises("Нельзя выдать право: Параметры системы", self.store.add, manager,
                    ivanov("Оператор Два", rights=frozenset({"settings"})), "1", "1")
        before = self.store.active()
        self.raises("Нет права изменять этого пользователя", self.store.update, manager, self.admin.id,
                    ivanov("Администратор", kind=ADMIN))
        self.raises("Нет права изменять этого пользователя", self.store.update, manager, op.id,
                    ivanov("Оператор О. О.", kind=MANAGER))
        self.assertEqual(self.store.active(), before)

    def test_last_admin(self):
        self.raises("Нельзя понизить последнего администратора", self.store.update, self.admin, self.admin.id,
                    ivanov("Администратор", kind=OPERATOR))
        self.raises("Нельзя удалить последнего администратора", self.store.delete, None, self.admin.id)
        self.store.add(self.admin, ivanov("Босс Б. Б.", kind=ADMIN), "1", "1")
        self.raises("Нельзя удалить себя", self.store.delete, self.admin, self.admin.id)

    def test_admin_rights_full(self):
        u = self.store.update(self.admin, self.admin.id, ivanov("Администратор", kind=ADMIN, rights=frozenset()))
        self.assertEqual(self.store.get(u.id).rights, DEFAULTS[ADMIN])

    def test_events(self):
        u = self.store.add(self.admin, ivanov(), "12", "12")
        self.store.update(self.admin, u.id, ivanov(full_name="Петров П. П.", rights=frozenset({"prices"})))
        self.store.update(self.admin, u.id, ivanov(full_name="Петров П. П.", rights=frozenset({"prices"})))
        self.store.delete(self.admin, u.id)
        events = self.store.events("2026-10-22T00:00:00", "2026-10-22T23:59:59")
        self.assertEqual([e.event for e in events], ["user_added", "user_changed", "user_deleted"])
        self.assertTrue(all(e.who == self.admin.full_name for e in events))
        self.assertIn("ФИО: ", events[1].details)
        self.assertNotIn("логин", " ".join(e.details.lower() for e in events))
        self.assertIn("права: ", events[1].details)
        self.assertNotIn("12", events[1].details.replace("740000000000", ""))
        NOW[0] = datetime(2026, 10, 23, 9, 0, 0)
        self.store.log(u, LOGIN)
        self.assertEqual(len(self.store.events("2026-10-22T00:00:00", "2026-10-22T23:59:59")), 3)
        self.assertEqual(self.store.last_login_id(), u.id)
        self.assertEqual(self.store.events("2026-10-23T00:00:00", "2026-10-23T23:59:59")[0].who, u.full_name)
        self.store.log(None, "denied")
        self.assertEqual(self.store.events("2026-10-23T00:00:00", "2026-10-23T23:59:59")[-1].who, "—")


if __name__ == "__main__":
    unittest.main()
