"""Права по типам пользователей и пароли (users/rights.py, users/passwords.py)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.users.passwords import check, make, valid  # noqa: E402
from azsfront.users.rights import (  # noqa: E402
    ADMIN, DEFAULTS, MANAGER, OPERATOR, RIGHTS, can_edit, deny_text, effective, grantable)


class Rights(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(DEFAULTS[OPERATOR], {"prices", "tank_block", "shop"})
        self.assertIn("users", DEFAULTS[MANAGER])
        self.assertNotIn("settings", DEFAULTS[MANAGER])
        self.assertNotIn("user_log", DEFAULTS[MANAGER])
        self.assertEqual(DEFAULTS[ADMIN], {r.key for r in RIGHTS})

    def test_admin_effective_all(self):
        self.assertEqual(effective(ADMIN, []), DEFAULTS[ADMIN])
        self.assertEqual(effective(OPERATOR, ["prices", "чужое"]), {"prices"})

    def test_can_edit(self):
        self.assertTrue(can_edit(ADMIN, frozenset(), MANAGER))
        mgr = DEFAULTS[MANAGER]
        self.assertTrue(can_edit(MANAGER, mgr, OPERATOR))
        self.assertFalse(can_edit(MANAGER, mgr, MANAGER))
        self.assertFalse(can_edit(MANAGER, mgr, ADMIN))
        self.assertFalse(can_edit(OPERATOR, DEFAULTS[OPERATOR], OPERATOR))
        given = frozenset({"users"})
        self.assertTrue(can_edit(OPERATOR, given, OPERATOR))
        self.assertFalse(can_edit(OPERATOR, given, MANAGER))

    def test_grantable(self):
        self.assertEqual(grantable(MANAGER, frozenset({"users", "prices"})), {"users", "prices"})
        self.assertEqual(grantable(ADMIN, frozenset()), DEFAULTS[ADMIN])

    def test_deny_text(self):
        self.assertEqual(deny_text("prices"), "Нет права: цены ГСМ")
        self.assertEqual(deny_text("tank_block"), "Нет права: блокировка резервуаров")
        self.assertEqual(deny_text("settings"), "Нет права: параметры системы")


class Passwords(unittest.TestCase):
    def test_passwords(self):
        self.assertTrue(valid("1"))
        self.assertTrue(valid("0000"))
        self.assertFalse(valid(""))
        self.assertFalse(valid("12a"))
        self.assertFalse(valid("１２"))
        a, b = make("1234"), make("1234")
        self.assertNotEqual(a[0], b[0])
        self.assertNotEqual(a[1], b[1])
        self.assertTrue(check("1234", *a))
        self.assertFalse(check("1235", *a))


if __name__ == "__main__":
    unittest.main()
