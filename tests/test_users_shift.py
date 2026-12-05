"""Окно «Смена» с пользователями: старший — вошедший, цены и прошлые смены — по праву."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from azsfront.ui.shiftpage import LegacyOpenDialog, OpenDialog, ShiftPage  # noqa: E402
from azsfront.users.journal import UserStore  # noqa: E402
from azsfront.users.model import DENIED, UserData  # noqa: E402
from azsfront.users.rights import DEFAULTS, MANAGER, OPERATOR  # noqa: E402
from azsfront.users.session import Session  # noqa: E402
import test_shiftpage  # noqa: E402
from test_shiftpage import Base  # noqa: E402


class UsersBase(Base):
    with_kassa = False

    def setUp(self):
        orig = test_shiftpage.MainMenu

        def with_session(*a, **kw):
            self.store = UserStore(self.journal)
            self.admin = next(u for u in self.store.active() if u.full_name == "Администратор")
            self.op = self.store.add(self.admin, UserData("Петров П. П.", OPERATOR,
                                                          DEFAULTS[OPERATOR], inn="740000000001"), "1", "1")
            self.mgr = self.store.add(self.admin, UserData("Сидоров С. С.", MANAGER,
                                                           DEFAULTS[MANAGER]), "1", "1")
            self.session = Session(self.store)
            self.session.login_trusted(self.op.id)
            return orig(*a, session=self.session, **kw)

        test_shiftpage.MainMenu = with_session
        self.addCleanup(lambda: setattr(test_shiftpage, "MainMenu", orig))
        super().setUp()
        self.asked = []

        orig_ask = ShiftPage.__dict__["ask_open"]
        self.addCleanup(lambda: setattr(ShiftPage, "ask_open", orig_ask))

        def ask(parent, session):
            self.asked.append(session.full_name)
            return True

        ShiftPage.ask_open = staticmethod(ask)

    def denied(self):
        return [e for e in self.store.events("", "9999") if e.event == DENIED]


class ShiftUsers(UsersBase):
    def test_open_by_logged_user(self):
        self.open_shift()
        self.assertEqual(self.asked, ["Петров П. П."])
        self.assertEqual(self.menu.shift.cashier(), ("Петров П. П.", "740000000001"))

    def test_no_user_does_not_open(self):
        self.session._uid = None
        self.page.open_shift()
        self.assertEqual(self.asked, [])
        self.assertFalse(self.menu.shift.is_open)

    def test_open_cancel_does_not_open(self):
        ShiftPage.ask_open = staticmethod(lambda parent, session: False)
        self.page.btn_open.click()
        self.assertFalse(self.menu.shift.is_open)

    def test_open_by_chosen_user_updates_menu(self):
        """Выбранный в окне становится вошедшим и старшим; доступ меню обновляется."""
        def ask(parent, session):
            return session.login(self.mgr.id, "1")

        ShiftPage.ask_open = staticmethod(ask)
        self.assertFalse(self.menu.buttons["Администратор"].isEnabled())      # оператор
        self.open_shift()
        self.assertEqual(self.session.user.id, self.mgr.id)
        self.assertEqual(self.menu.shift.cashier(), ("Сидоров С. С.", ""))
        self.assertIn("Сидоров С. С.", self.menu.user_label.text())
        self.assertTrue(self.menu.buttons["Администратор"].isEnabled())     # доступ — по правам менеджера

    def dialog(self):
        dlg = OpenDialog(None, self.session)
        self.addCleanup(dlg.close)
        return dlg

    def pick(self, dlg, user):
        if dlg.user.findData(user.id) < 0:
            self.fail("нет в списке")
        dlg.select_user(user.id)

    def test_open_dialog_layout(self):
        dlg = self.dialog()
        self.assertEqual(dlg.windowTitle(), "Открытие смены")
        self.assertEqual(dlg.btn_ok.text(), "ОТКРЫТЬ")
        self.assertTrue(dlg.btn_ok.isDefault())
        names = [dlg.user.itemText(i) for i in range(dlg.user.count())]
        self.assertEqual(names, sorted(names, key=str.casefold))
        self.assertIn("Администратор", names)
        self.assertEqual(dlg.user.currentData(), self.op.id)       # курсор на вошедшем
        self.assertEqual(dlg.password.echoMode(), dlg.password.EchoMode.Password)

    def test_open_dialog_right_password(self):
        dlg = self.dialog()
        self.pick(dlg, self.mgr)
        dlg.password.setText("1")
        dlg.btn_ok.click()
        self.assertEqual(dlg.result(), QDialog.Accepted)
        self.assertEqual(self.session.user.id, self.mgr.id)
        events = [e.event for e in self.store.events("", "9999")]
        self.assertEqual(events[-2:], ["logout", "login"])

    def test_open_dialog_wrong_password(self):
        dlg = self.dialog()
        self.pick(dlg, self.mgr)
        dlg.password.setText("9")
        dlg.btn_ok.click()
        self.assertNotEqual(dlg.result(), QDialog.Accepted)
        self.assertEqual(dlg.error_label.text(), "Неверный пароль")
        self.assertEqual(dlg.password.text(), "")
        self.assertEqual(self.session.user.id, self.op.id)

    def test_open_dialog_empty_password_asks_for_password(self):
        """Пустой пароль — не попытка входа: окно не принимает его, подсказывает «Введите пароль» (коммит 5ab240c)."""
        dlg = self.dialog()
        dlg.btn_ok.click()
        self.assertEqual(dlg.error_label.text(), "Введите пароль")
        self.assertNotEqual(dlg.result(), QDialog.Accepted)

    def test_legacy_dialog_read_only(self):
        dlg = LegacyOpenDialog(None, "А", "")
        self.assertTrue(dlg.by.isReadOnly())
        self.assertTrue(dlg.inn.isReadOnly())

    def test_prices_by_right(self):
        calls = []
        orig = ShiftPage.__dict__["edit_prices"]
        self.addCleanup(lambda: setattr(ShiftPage, "edit_prices", orig))
        ShiftPage.edit_prices = staticmethod(lambda parent, menu: calls.append(1))
        self.page.refresh()
        self.assertTrue(self.page.btn_prices.isEnabled())
        self.store.update(self.admin, self.op.id, UserData(
            "Петров П. П.", OPERATOR, DEFAULTS[OPERATOR] - {"prices"}, inn="740000000001"))
        self.page.refresh()
        self.assertFalse(self.page.btn_prices.isEnabled())
        self.assertEqual(self.page.btn_prices.toolTip(), "Нет права: цены ГСМ")
        self.page.prices()
        self.assertEqual(calls, [])
        self.assertEqual(len(self.denied()), 1)

    def test_past_by_right(self):
        self.open_shift()
        self.menu.shift.close(False, None)
        self.page.refresh()
        self.open_shift()
        rp = self.page.reports_page
        self.page.btn_reports.click()
        self.assertFalse(rp.from_box.isEnabled())
        self.assertEqual(rp.from_box.toolTip(), "Нет права: отчёты за прошлые смены")
        rp.from_box.setCurrentIndex(1)                  # программно — отказ записан, отбор вернулся на свою смену
        self.assertEqual(rp.from_box.currentData(), self.menu.shift.current().id)
        self.assertEqual(len(self.denied()), 1)
        self.session.login_trusted(self.mgr.id)
        self.page.btn_reports.click()
        self.assertTrue(rp.from_box.isEnabled())
        self.assertEqual(rp.from_box.toolTip(), "")
        rp.from_box.setCurrentIndex(1)
        self.assertEqual(rp.from_box.currentData(), self.menu.shift.sj.last_closed().id)
        self.assertEqual(len(self.denied()), 1)
        self.assertIn("Сидоров С. С.", rp.html())       # «Сформировал» — вошедший


if __name__ == "__main__":
    unittest.main()


class PricesAuthor(UsersBase):
    def test_price_change_author_is_logged_user(self):
        """С сессией автор изменения цены — ФИО вошедшего, а не workstation.cashier."""
        import json
        from azsfront.ui.pricesdialog import PricesDialog
        self.menu.config.setdefault("workstation", {})["cashier"] = "Старый Кассир"
        self.menu.config_path.write_text(json.dumps(self.menu.config, ensure_ascii=False), encoding="utf-8")
        orig = PricesDialog.__dict__["ask_confirm"]
        self.addCleanup(lambda: setattr(PricesDialog, "ask_confirm", orig))
        PricesDialog.ask_confirm = staticmethod(lambda parent, lines, warnings: True)
        self.session.login_trusted(self.mgr.id)
        self.menu.apply_config = lambda cfg: True           # пересборку станции не проверяем
        dlg = PricesDialog(self.menu)
        dlg.BROADCAST_WAIT_S = 0.1
        dlg._broadcast = lambda *a, **kw: None
        row = next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 0).text() == "АИ-92")
        old = dlg.table.item(row, 1).text().replace(",", ".")
        dlg.table.item(row, 2).setText(str(float(old) + 1).replace(".", ",") + "0")
        dlg.btn_save.click()
        rows = self.menu.shift.sj.price_changes()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["by"], "Сидоров С. С.")
