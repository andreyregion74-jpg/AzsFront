"""Session: кто вошёл и что может."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from azsfront.controller import Journal
from azsfront.users.journal import UserStore
from azsfront.users.model import DENIED, LOGIN, LOGIN_FAILED, LOGOUT, UserData
from azsfront.users.rights import DEFAULTS, OPERATOR
from azsfront.users.session import Session, allowed


def op(name: str) -> UserData:
    return UserData(name, OPERATOR, DEFAULTS[OPERATOR], inn="740000000000")


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.journal = Journal(":memory:")
        self.addCleanup(self.journal.db.close)
        self.store = UserStore(self.journal)
        self.admin = self.store.active()[0]
        self.a = self.store.add(self.admin, op("Алов А."), "1", "1")
        self.b = self.store.add(self.admin, op("Блов Б."), "2", "2")
        self.session = Session(self.store)

    def events(self):
        return [(e.event, e.who, e.details) for e in self.store.events("0", "9")]

    def tail(self, n):
        return self.events()[-n:]

    def test_login_ok_and_failed(self):
        self.assertFalse(self.session.login(self.a.id, "9"))
        self.assertIsNone(self.session.user)
        self.assertEqual(self.session.full_name, "")
        self.assertEqual(self.session.inn, "")
        self.assertEqual(self.tail(1)[0][:2], (LOGIN_FAILED, "Алов А."))
        self.assertTrue(self.session.login(self.a.id, "1"))
        self.assertEqual(self.session.full_name, "Алов А.")
        self.assertEqual(self.session.inn, "740000000000")
        self.assertEqual(self.tail(1)[0][:2], (LOGIN, "Алов А."))

    def test_switch_user_logs_logout(self):
        self.session.login(self.a.id, "1")
        self.session.login(self.b.id, "2")
        self.assertEqual([e[:2] for e in self.tail(3)],
                         [(LOGIN, "Алов А."), (LOGOUT, "Алов А."), (LOGIN, "Блов Б.")])

    def test_failed_keeps_previous(self):
        self.session.login(self.a.id, "1")
        self.assertFalse(self.session.login(self.b.id, "0"))
        self.assertEqual(self.session.user.id, self.a.id)
        self.assertEqual(self.tail(1)[0][:2], (LOGIN_FAILED, "Блов Б."))

    def test_login_log_failure_keeps_previous(self):
        self.session.login(self.a.id, "1")
        real = self.store.log

        def boom(user, event, details=""):
            if event == LOGIN:
                raise RuntimeError("disk")
            real(user, event, details)

        self.store.log = boom
        with self.assertRaises(RuntimeError):
            self.session.login(self.b.id, "2")
        self.assertEqual(self.session.user.id, self.a.id)

    def test_login_trusted(self):
        self.session.login_trusted(self.a.id)
        self.assertEqual(self.session.full_name, "Алов А.")
        self.assertEqual(self.tail(1)[0][0], LOGIN)

    def test_can_follows_store(self):
        self.session.login(self.a.id, "1")
        self.assertTrue(self.session.can("prices"))
        rights = DEFAULTS[OPERATOR] - {"prices"}
        self.store.update(self.admin, self.a.id, UserData("Алов А.", OPERATOR, rights))
        self.assertFalse(self.session.can("prices"))
        self.store.delete(self.admin, self.a.id)
        self.assertIsNone(self.session.user)
        self.assertFalse(self.session.can("prices"))
        self.assertEqual(self.session.full_name, "")

    def test_require_logs_denied(self):
        self.session.login(self.a.id, "1")
        self.assertFalse(self.session.require("settings", "Главное меню"))
        self.assertEqual(self.tail(1)[0], (DENIED, "Алов А.", "Параметры системы: Главное меню"))
        n = len(self.events())
        self.assertTrue(self.session.require("prices"))
        self.assertEqual(len(self.events()), n)

    def test_allowed_none(self):
        self.assertTrue(allowed(None, "settings"))
        self.session.login(self.a.id, "1")
        self.assertFalse(allowed(self.session, "settings", "Меню"))
        self.assertTrue(allowed(self.session, "prices"))


if __name__ == "__main__":
    unittest.main()
