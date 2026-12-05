"""Окно входа и главное меню с пользователями: кнопки по правам, «Пароль», демо-пользователи."""

import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QDialog  # noqa: E402

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.stationcfg import migrate  # noqa: E402
from azsfront.ui.logindialog import LoginDialog  # noqa: E402
from azsfront.ui.mainmenu import DEMO_CASHIER, MainMenu, demo_session, demo_tanks  # noqa: E402
from azsfront.users.journal import UserStore  # noqa: E402
from azsfront.users.model import DENIED, UserData  # noqa: E402
from azsfront.users.rights import DEFAULTS, OPERATOR  # noqa: E402
from azsfront.users.session import Session  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
LOGIN_TIP = "Войдите: кнопка «Пароль»"


class UsersMenu(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, _ = migrate(demo_tanks(default_config()))
        self.journal = Journal(":memory:")
        self.store = UserStore(self.journal)
        self.admin = next(u for u in self.store.active() if u.full_name == "Администратор")
        self.op = self.store.add(self.admin, UserData("Иванов И. И.", OPERATOR, DEFAULTS[OPERATOR]),
                                 "1", "1")
        self.session = Session(self.store)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.journal.close)

    def menu(self, session="own", **kw):
        s = self.session if session == "own" else session
        m = MainMenu(Station(self.cfg, self.journal), self.cfg, self.journal, Path(self.tmp.name) / "config.json",
                     session=s, **kw)
        self.addCleanup(m.close)
        self.addCleanup(m.gauges.stop)
        return m

    def enabled(self, m):
        return {n for n, b in m.buttons.items() if b.isEnabled()}

    def test_no_user_only_password_and_exit(self):
        m = self.menu()
        self.assertEqual(self.enabled(m), {"Пароль", "Выход"})
        self.assertEqual(m.buttons["Управление"].toolTip(), LOGIN_TIP)
        self.assertEqual(m.user_label.text(), LOGIN_TIP)

    def test_operator_buttons(self):
        m = self.menu()
        self.session.login_trusted(self.op.id)
        m.update_access()
        self.assertEqual(self.enabled(m), {"Управление", "Смена", "Пароль", "Выход"})
        self.assertEqual(m.buttons["Настройка"].toolTip(), "Нет права: параметры системы")
        self.assertEqual(m.user_label.text(), "Пользователь: Иванов И. И.")

    def test_admin_buttons(self):
        m = self.menu()
        self.session.login_trusted(self.admin.id)
        m.update_access()
        self.assertEqual(self.enabled(m), {"Управление", "Смена", "Администратор", "Настройка", "Пароль", "Выход"})

    def test_closing_overrides_rights(self):
        m = self.menu()
        self.session.login_trusted(self.admin.id)
        m.set_closing(True)
        self.assertFalse(m.buttons["Управление"].isEnabled())
        m.set_closing(False)
        self.assertTrue(m.buttons["Управление"].isEnabled())

    def test_password_button_switches_user(self):
        m = self.menu()
        aid = self.admin.id

        def fake(parent, session):
            return session.login(aid, "0000")

        with mock.patch.object(MainMenu, "ask_login", staticmethod(fake)):
            m.buttons["Пароль"].click()
        self.assertIn("Администратор", m.user_label.text())
        self.assertTrue(m.buttons["Настройка"].isEnabled())

    def test_switch_keeps_workstation(self):
        m = self.menu()
        self.session.login_trusted(self.op.id)
        m.update_access()
        m.shift.ensure_open_demo(m.station, self.session.full_name, "")
        m._show_workstation()
        ws = m.workstation
        m.station.poll_once()
        nz = m.station.find(1, 1)
        m.station.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertIsNotNone(nz.order)
        m.back_to_menu()
        self.session.login(self.admin.id, "0000")
        m.update_access()
        m._show_workstation()
        self.assertIs(m.workstation, ws)
        self.assertIsNotNone(m.station.find(1, 1).order)
        self.assertTrue(m.buttons["Настройка"].isEnabled())

    def test_open_settings_denied(self):
        m = self.menu()
        self.session.login_trusted(self.op.id)
        with mock.patch("azsfront.ui.mainmenu.SettingsWindow") as sw:
            m.open_settings()
        sw.assert_not_called()
        t0 = "0000-00-00"
        ev = self.store.events(t0, "9999-12-31T23:59:59")
        self.assertTrue(any(e.event == DENIED for e in ev))

    def test_login_dialog(self):
        self.session.login_trusted(self.op.id)
        self.session.login_trusted(self.admin.id)           # последний вошедший — администратор
        self.session.login_trusted(self.op.id)
        d = LoginDialog(None, self.session)
        self.assertEqual(d.user.currentText(), "Иванов И. И.")
        d.password.setText("999")
        d.btn_ok.click()
        self.assertEqual(d.error_label.text(), "Неверный пароль")
        self.assertEqual(d.password.text(), "")
        self.assertEqual(self.session.user.id, self.op.id)
        d.user.setCurrentIndex(d.user.findText("Администратор"))
        d.password.setText("0000")
        d.btn_ok.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        self.assertEqual(self.session.user.id, self.admin.id)
        d2 = LoginDialog(None, self.session)
        d2.btn_cancel.click()
        self.assertEqual(self.session.user.id, self.admin.id)

    def test_login_window_cannot_be_closed_or_minimized(self):
        from PySide6.QtCore import Qt
        d = LoginDialog(None, self.session)
        self.assertEqual(d.windowTitle(), "Регистрация пользователя")
        self.assertEqual((d.btn_ok.text(), d.btn_cancel.text()), ("ПРИНЯТЬ", "ОТМЕНА"))
        flags = d.windowFlags()
        self.assertFalse(flags & Qt.WindowCloseButtonHint)
        self.assertFalse(flags & Qt.WindowMinimizeButtonHint)
        self.assertFalse(flags & Qt.WindowMaximizeButtonHint)
        d.show()
        d.close()                                           # Alt+F4: окно остаётся
        self.assertTrue(d.isVisible())
        d.btn_cancel.click()
        self.assertFalse(d.isVisible())
        self.assertEqual(d.result(), QDialog.Rejected)

    def test_enter_logs_one_failed_event(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from azsfront.users.model import LOGIN_FAILED
        d = LoginDialog(None, self.session)
        d.show()
        d.password.setFocus()
        QTest.keyClicks(d.password, "123")
        QTest.keyClick(d.password, Qt.Key_Return)
        ev = [e for e in self.store.events("0000-00-00", "9999-12-31T23:59:59") if e.event == LOGIN_FAILED]
        self.assertEqual(len(ev), 1)
        self.assertEqual(d.error_label.text(), "Неверный пароль")
        d.btn_ok.click()                                    # пустой пароль — попытки нет
        ev = [e for e in self.store.events("0000-00-00", "9999-12-31T23:59:59") if e.event == LOGIN_FAILED]
        self.assertEqual(len(ev), 1)
        d.close()

    def test_menu_without_session_unchanged(self):
        m = self.menu(session=None)
        for n in ("Управление", "Смена", "Настройка"):
            self.assertTrue(m.buttons[n].isEnabled(), n)
        self.assertTrue(m.user_label.isHidden())

    def test_demo_session(self):
        j = Journal(":memory:")
        self.addCleanup(j.close)
        s = demo_session(j)
        demo_session(j)
        names = sorted(u.full_name for u in s.store.active())
        self.assertEqual(names, sorted(["Администратор", "Демо Администратор", DEMO_CASHIER, "Демо Менеджер"]))
        self.assertEqual(s.full_name, DEMO_CASHIER)
        m = self.menu(session=s, demo=True)
        self.assertEqual(m.shift.cashier()[0], DEMO_CASHIER)


if __name__ == "__main__":
    unittest.main()
