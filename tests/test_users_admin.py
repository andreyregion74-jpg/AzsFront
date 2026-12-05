"""Окно «Администратор»: карточка пользователя, список, журнал, кнопка в меню."""

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QDialog  # noqa: E402

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.stationcfg import migrate  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.adminpage import AdminPage  # noqa: E402
from azsfront.ui.mainmenu import MainMenu, demo_tanks  # noqa: E402
from azsfront.ui.userdialog import UserDialog  # noqa: E402
from azsfront.users.journal import UserStore  # noqa: E402
from azsfront.users.model import UserData  # noqa: E402
from azsfront.users.rights import ADMIN, DEFAULTS, MANAGER, OPERATOR  # noqa: E402
from azsfront.users.session import Session  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


class AdminBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, _ = migrate(demo_tanks(default_config()))
        self.journal = Journal(":memory:")
        self.store = UserStore(self.journal)
        self.admin = next(u for u in self.store.active() if u.full_name == "Администратор")
        self.op = self.store.add(self.admin, UserData("Иванов И. И.", OPERATOR, DEFAULTS[OPERATOR]), "1", "1")
        self.mgr = self.store.add(self.admin, UserData("Петров П. П.", MANAGER, DEFAULTS[MANAGER]), "1", "1")
        self.session = Session(self.store)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.journal.close)

    def enter(self, user):
        self.session.login_trusted(user.id)

    def dialog(self, user=None):
        d = UserDialog(None, self.session, user)
        self.addCleanup(d.close)
        return d

    def menu(self):
        m = MainMenu(Station(self.cfg, self.journal), self.cfg, self.journal, Path(self.tmp.name) / "config.json",
                     session=self.session)
        self.addCleanup(m.close)
        self.addCleanup(m.gauges.stop)
        return m

    def page(self):
        p = AdminPage(self.menu())
        self.addCleanup(p.close)
        p.show_main()
        return p


class CardTests(AdminBase):
    def test_card_admin_checks_disabled(self):
        self.enter(self.admin)
        d = self.dialog()
        d.kind.setCurrentIndex(d.kind.findData(ADMIN))
        self.assertTrue(all(c.isChecked() and not c.isEnabled() for c in d.checks.values()))
        d.kind.setCurrentIndex(d.kind.findData(OPERATOR))
        self.assertEqual({k for k, c in d.checks.items() if c.isChecked()}, set(DEFAULTS[OPERATOR]))

    def test_card_module_tooltip(self):
        self.enter(self.admin)
        d = self.dialog()
        self.assertEqual(d.checks["goods"].toolTip(), "Действует с модулем Магазин")
        self.assertEqual(d.checks["prices"].toolTip(), "")
        self.assertEqual(d.checks["users"].toolTip(), "менеджер — только операторы")
        self.assertEqual(d.checks["composite"].toolTip(), "нужен справочник; Действует с модулем Магазин")

    def test_card_save_error_stays(self):
        self.enter(self.admin)
        d = self.dialog()
        d.full_name.setText("Сидоров")
        d.password.setText("1")
        d.repeat.setText("2")
        d.btn_ok.click()
        self.assertEqual(d.error_label.text(), "Пароли не совпадают")
        self.assertNotEqual(d.result(), QDialog.Accepted)
        self.assertNotIn("Сидоров", [u.full_name for u in self.store.active()])

    def test_card_save_ok(self):
        self.enter(self.admin)
        d = self.dialog()
        d.full_name.setText("Сидоров")
        d.password.setText("5")
        d.repeat.setText("5")
        d.btn_ok.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        new = next(u for u in self.store.active() if u.full_name == "Сидоров")
        self.assertTrue(self.store.verify(new.id, "5"))

    def test_card_has_no_login_field(self):
        self.enter(self.admin)
        d = self.dialog()
        self.assertFalse(hasattr(d, "login"))
        labels = [d.layout().itemAt(0).layout().labelForField(w).text() for w in (d.full_name, d.kind)]
        self.assertEqual(labels, ["ФИО", "Тип"])

    def test_card_duplicate_full_name(self):
        self.enter(self.admin)
        d = self.dialog()
        d.full_name.setText("  иванов и. и.")
        d.password.setText("5")
        d.repeat.setText("5")
        d.btn_ok.click()
        self.assertEqual(d.error_label.text(), "Пользователь «иванов и. и.» уже есть")
        self.assertNotEqual(d.result(), QDialog.Accepted)

    def test_card_manager(self):
        self.enter(self.mgr)
        d = self.dialog()
        self.assertEqual([d.kind.itemText(i) for i in range(d.kind.count())], ["Оператор"])
        self.assertFalse(d.checks["settings"].isEnabled())

    def test_existing_card_no_password_fields(self):
        self.enter(self.admin)
        d = self.dialog(self.op)
        self.assertIsNone(d.password)
        self.assertEqual(d.full_name.text(), "Иванов И. И.")

    def test_existing_card_update(self):
        self.enter(self.admin)
        d = self.dialog(self.op)
        d.inn.setText("123456789012")
        d.btn_ok.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        self.assertEqual(self.store.get(self.op.id).inn, "123456789012")


class PageTests(AdminBase):
    @staticmethod
    def names(p):
        return [p.table.item(r, 0).text() for r in range(p.table.rowCount())]

    def test_users_table_has_no_login_column(self):
        self.enter(self.admin)
        p = self.page()
        heads = [p.table.horizontalHeaderItem(c).text() for c in range(p.table.columnCount())]
        self.assertEqual(heads, ["ФИО", "Тип", "ИНН"])

    def test_settings_like_layout(self):
        from PySide6.QtWidgets import QLabel
        self.enter(self.admin)
        p = self.page()
        bars = {w.text() for w in p.findChildren(QLabel) if "padding: 6px" in w.styleSheet()}
        self.assertEqual(bars, {"РАЗДЕЛЫ", "ПОЛЬЗОВАТЕЛИ", "ЖУРНАЛ ПОЛЬЗОВАТЕЛЕЙ", "ОБНОВЛЕНИЕ ПРОГРАММЫ"})
        self.assertEqual(p.sections.maximumWidth(), theme.px(260))
        self.assertTrue(p.btn_back.font().bold())
        self.assertTrue(p.btn_add.font().bold())
        # «Назад» — отдельной строкой под обеими колонками: ниже таблицы и ниже списка разделов
        p.resize(900, 600)
        p.show()
        self.addCleanup(p.hide)
        self.assertGreater(p.btn_back.geometry().top(), p.sections.geometry().bottom())
        self.assertGreater(p.btn_back.geometry().left(), p.sections.geometry().right())

    def test_error_label_like_settings_page(self):
        self.enter(self.admin)
        p = self.page()
        self.assertTrue(p.error_label.font().bold())
        self.assertIn("padding", p.error_label.styleSheet())

    def test_admin_page_sections(self):
        self.enter(self.mgr)
        p = self.page()
        self.assertEqual([p.sections.item(i).text() for i in range(p.sections.count())], ["Пользователи"])
        self.enter(self.admin)
        p.show_main()
        self.assertEqual([p.sections.item(i).text() for i in range(p.sections.count())],
                         ["Пользователи", "Журнал пользователей", "Обновление"])

    def test_users_table_manager_sees_operators(self):
        self.enter(self.mgr)
        p = self.page()
        self.assertEqual(self.names(p), ["Иванов И. И."])

    def test_delete(self):
        self.store.add(self.admin, UserData("Второй админ", ADMIN, DEFAULTS[ADMIN]), "1", "1")
        self.enter(self.admin)
        p = self.page()
        with mock.patch.object(AdminPage, "ask_yes", staticmethod(lambda parent, text: True)):
            p.table.selectRow(self.names(p).index("Иванов И. И."))
            p.btn_delete.click()
            self.assertNotIn("Иванов И. И.", self.names(p))
            self.assertTrue(self.store.get(self.op.id).deleted)
            p.table.selectRow(self.names(p).index("Администратор"))
            p.btn_delete.click()
        self.assertEqual(p.error_label.text(), "Нельзя удалить себя")

    def test_delete_question_text(self):
        self.enter(self.admin)
        p = self.page()
        asked = []
        with mock.patch.object(AdminPage, "ask_yes", staticmethod(lambda parent, text: asked.append(text) or False)):
            p.table.selectRow(self.names(p).index("Иванов И. И."))
            p.btn_delete.click()
        self.assertEqual(asked, ["Удалить пользователя Иванов И. И.?"])
        self.assertFalse(self.store.get(self.op.id).deleted)

    def test_add_and_edit_use_dialog(self):
        self.enter(self.admin)
        p = self.page()
        calls = []
        with mock.patch.object(AdminPage, "edit_user",
                               staticmethod(lambda parent, session, user: calls.append(user) or False)):
            p.btn_add.click()
            p.table.selectRow(0)
            p.btn_edit.click()
        self.assertIsNone(calls[0])
        self.assertEqual(calls[1].id, p.table.item(0, 0).data(256))

    def test_events_view(self):
        self.enter(self.admin)
        self.session.login(self.op.id, "wrong")
        self.session.login_trusted(self.op.id)
        self.session.require("users", "проверка")
        self.enter(self.admin)
        p = self.page()
        p.btn_show.click()
        rows = [[p.events.item(r, c).text() for c in range(4)] for r in range(p.events.rowCount())]
        titles = {r[2] for r in rows}
        self.assertTrue({"Вход", "Отказ в праве", "Неверный пароль"} <= titles)
        self.assertEqual(rows[0][0][:10], date.today().strftime("%d.%m.%Y"))


class MenuAdminButton(AdminBase):
    def test_menu_admin_button(self):
        m = self.menu()
        self.assertFalse(m.buttons["Администратор"].isEnabled())
        self.enter(self.admin)
        m.update_access()
        self.assertTrue(m.buttons["Администратор"].isEnabled())
        m.buttons["Администратор"].click()
        self.assertIsInstance(m.stack.currentWidget(), AdminPage)
        m.admin_page.back.emit()
        self.assertIs(m.stack.currentWidget(), m.menu_page)

    def test_operator_button_grey(self):
        m = self.menu()
        self.enter(self.op)
        m.update_access()
        self.assertFalse(m.buttons["Администратор"].isEnabled())
        self.assertEqual(m.buttons["Администратор"].toolTip(), "Нет права: пользователи")

    def test_no_session_enabled(self):
        m = MainMenu(Station(self.cfg, self.journal), self.cfg, self.journal, Path(self.tmp.name) / "c.json")
        self.addCleanup(m.close)
        self.addCleanup(m.gauges.stop)
        self.assertTrue(m.buttons["Администратор"].isEnabled())


if __name__ == "__main__":
    unittest.main()
