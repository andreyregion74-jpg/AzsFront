"""Пользователи в «Управлении»: блокировка резервуаров по праву, кассир чеков, настройка «произвольный чек»."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.kassa.emul import EmulKassa  # noqa: E402
from azsfront.kassa.fuel import FuelReceipts  # noqa: E402
from azsfront.kassa.journal import ReceiptJournal  # noqa: E402
from azsfront.kassa.service import KassaService  # noqa: E402
from azsfront.levels.journal import TankJournal  # noqa: E402
from azsfront.shift.journal import ShiftJournal  # noqa: E402
from azsfront.stationcfg import check, migrate, runtime  # noqa: E402
from azsfront.ui.mainmenu import demo_tanks  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from azsfront.users.journal import UserStore  # noqa: E402
from azsfront.users.model import DENIED, UserData  # noqa: E402
from azsfront.shift.service import ShiftService  # noqa: E402
from azsfront.users.rights import DEFAULTS, OPERATOR  # noqa: E402
from azsfront.users.session import Session  # noqa: E402
from test_kassa_fuel import CONFIG  # noqa: E402
from test_stationcfg import new_cfg  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


class TankBlock(unittest.TestCase):
    def setUp(self):
        self.journal = Journal(":memory:")
        self.store = UserStore(self.journal)
        self.admin = next(u for u in self.store.active() if u.full_name == "Администратор")
        self.cfg = runtime(migrate(demo_tanks(default_config()))[0])
        self.tj = TankJournal(self.journal)
        self.addCleanup(self.journal.close)

    def ws(self, rights) -> tuple[Workstation, Session]:
        u = self.store.add(self.admin, UserData("Иванов И. И.", OPERATOR, frozenset(rights)), "1", "1")
        session = Session(self.store)
        session.login_trusted(u.id)
        w = Workstation(Station(self.cfg, self.journal), self.cfg, self.journal, tank_journal=self.tj,
                        session=session)
        self.addCleanup(close_ws, w)
        return w, session

    def test_tank_block_denied(self):
        w, _ = self.ws(DEFAULTS[OPERATOR] - {"tank_block"})
        with mock.patch.object(Workstation, "ask_yes", staticmethod(lambda *_: True)):
            w.toggle_tank_block(1)
        self.assertEqual(self.tj.blocked(), set())
        texts = [m.text for m in w.board.active(w.clock())]
        self.assertIn("Нет права: блокировка резервуаров", texts)
        events = self.store.events("0000", "9999")
        self.assertTrue(any(e.event == DENIED for e in events))

    def test_tank_block_by_logged_user(self):
        w, _ = self.ws(DEFAULTS[OPERATOR])
        with mock.patch.object(Workstation, "ask_yes", staticmethod(lambda *_: True)):
            w.toggle_tank_block(1)
        self.assertEqual(self.tj.blocked(), {1})
        self.assertEqual(self.tj.db.execute("SELECT user FROM tank_events WHERE kind='block'").fetchone()[0],
                         "Иванов И. И.")


class Cashier(unittest.TestCase):
    def setUp(self):
        self.journal = Journal(":memory:")
        self.kassa = EmulKassa()
        self.svc = KassaService(self.kassa)
        self.svc.start()
        self.addCleanup(self.journal.close)
        self.addCleanup(self.svc.stop)

    def receipts(self, who, shifts):
        return FuelReceipts(CONFIG, ReceiptJournal(self.journal), self.svc, shifts=shifts, who=who)

    def test_cashier_without_shift_is_logged_user(self):
        fr = self.receipts(lambda: ("Петров П. П.", "740000000001"), ShiftJournal(self.journal))
        self.assertEqual(fr._cashier(), ("Петров П. П.", "740000000001"))

    def test_cashier_is_senior_even_if_deleted(self):
        sj = ShiftJournal(self.journal)
        sj.open("Иванов И. И.", "740011112222", "2026-10-22T08:00:00")
        fr = self.receipts(lambda: ("Петров П. П.", "740000000001"), sj)   # Иванов удалён, вошёл Петров
        self.assertEqual(fr._cashier(), ("Иванов И. И.", "740011112222"))

    def test_workstation_passes_who(self):
        store = UserStore(self.journal)
        admin = next(u for u in store.active() if u.full_name == "Администратор")
        u = store.add(admin, UserData("Петров П. П.", OPERATOR, DEFAULTS[OPERATOR], inn="740000000001"),
                      "1", "1")
        session = Session(store)
        session.login_trusted(u.id)
        cfg = runtime(migrate(default_config())[0])
        w = Workstation(Station(cfg, self.journal), cfg, self.journal, kassa=self.svc, session=session)
        self.addCleanup(close_ws, w)
        self.assertEqual(w.receipts._cashier(), ("Петров П. П.", "740000000001"))


class ShiftHeader(unittest.TestCase):
    """Подпись смены в шапке «Управления»."""

    def setUp(self):
        self.journal = Journal(":memory:")
        self.store = UserStore(self.journal)
        self.admin = next(u for u in self.store.active() if u.full_name == "Администратор")
        self.svc = ShiftService(self.journal)
        self.cfg = runtime(migrate(default_config())[0])
        self.addCleanup(self.journal.close)

    def user(self, name):
        return self.store.add(self.admin, UserData(name, OPERATOR, DEFAULTS[OPERATOR]), "1", "1")

    def ws(self, entered=None, shift=True, session=True):
        s = None
        if session:
            s = Session(self.store)
            if entered is not None:
                s.login_trusted(entered.id)
        w = Workstation(Station(self.cfg, self.journal), self.cfg, self.journal,
                        shift=self.svc if shift else None, session=s)
        self.addCleanup(close_ws, w)
        return w, s

    def test_open_senior_differs_from_entered(self):
        senior, op = self.user("Иванов И. И."), self.user("Петров П. П.")
        self.svc.sj.open(senior.full_name, "", "2026-10-22T08:00:00")
        w, _ = self.ws(op)
        self.assertEqual(w.shift_label.text(), "Смена № 1 · старший: Иванов И. И. · оператор: Петров П. П.")

    def test_open_same_person(self):
        senior = self.user("Иванов И. И.")
        self.svc.sj.open(senior.full_name, "", "2026-10-22T08:00:00")
        w, _ = self.ws(senior)
        self.assertEqual(w.shift_label.text(), "Смена № 1 · старший: Иванов И. И.")

    def test_closed_shift(self):
        op = self.user("Петров П. П.")
        sh = self.svc.sj.open("Иванов И. И.", "", "2026-10-22T08:00:00")
        self.svc.sj.close(sh.id, "Иванов И. И.", "", "2026-10-22T20:00:00", True, None)
        w, _ = self.ws(op)
        self.assertEqual(w.shift_label.text(), "Смена закрыта · оператор: Петров П. П.")

    def test_no_entered_user(self):
        self.svc.sj.open("Иванов И. И.", "", "2026-10-22T08:00:00")
        w, _ = self.ws(None)
        self.assertEqual(w.shift_label.text(), "Смена № 1 · старший: Иванов И. И.")
        w2, _ = self.ws(None, session=False)
        self.assertEqual(w2.shift_label.text(), "Смена № 1 · старший: Иванов И. И.")

    def test_old_mode_closed_and_no_service(self):
        w, _ = self.ws(session=False)
        self.assertEqual(w.shift_label.text(), "Смена закрыта")
        w2, _ = self.ws(shift=False)
        self.assertEqual(w2.shift_label.text(), "")

    def test_tick_follows_changes(self):
        senior, op = self.user("Иванов И. И."), self.user("Петров П. П.")
        w, s = self.ws(op)
        self.assertEqual(w.shift_label.text(), "Смена закрыта · оператор: Петров П. П.")
        self.svc.sj.open(senior.full_name, "", "2026-10-22T08:00:00")
        w.tick()
        self.assertEqual(w.shift_label.text(), "Смена № 1 · старший: Иванов И. И. · оператор: Петров П. П.")
        s.login_trusted(senior.id)
        w.tick()
        self.assertEqual(w.shift_label.text(), "Смена № 1 · старший: Иванов И. И.")

    def test_long_name_does_not_push_tank_strip(self):
        short, long_ = self.user("Иванов И. И."), self.user("Очень-Длиннофамильный Константин Александрович-Младший")
        self.svc.sj.open(long_.full_name, "", "2026-10-22T08:00:00")

        def widths(entered):
            w, _ = self.ws(entered)
            w.resize(1280, 800)
            w.show()
            app.processEvents()
            self.addCleanup(w.hide)
            return w, w.tank_strip.width(), w.width()

        w1, tank1, _ = widths(short)
        w2, tank2, win2 = widths(long_)
        self.assertLess(w2.shift_label.minimumSizeHint().width(), 50)
        self.assertEqual(win2, 1280)
        self.assertTrue(w2.shift_label.text().startswith("Смена № 1 · старший: Очень-Длинно"))
        self.assertEqual(w2.shift_label.toolTip(), w2.shift_label.text())
        self.assertLessEqual(w2.shift_label.fontMetrics().horizontalAdvance(w2.shift_label.displayed_text()),
                             w2.shift_label.width())
        self.assertEqual(tank1, tank2)
        self.assertGreater(tank2, 500)

    def test_look_keeps_font_like_date(self):
        from azsfront.ui import theme
        w, _ = self.ws(None)
        self.addCleanup(theme.apply_theme, None, theme._state["name"], theme._state["large"])
        w.set_look("dark", True)
        self.assertEqual(w.shift_label.font().pixelSize(), w.date_label.font().pixelSize())


class SettingsTest(unittest.TestCase):
    def test_settings_free_receipt(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = new_cfg()
        w = SettingsWindow(None, cfg, Path(tmp.name) / "config.json")
        self.addCleanup(w.deleteLater)
        w.open_page("control")
        page = w.stack.currentWidget()
        self.assertFalse(hasattr(page, "cashier"))
        page.free_receipt.setChecked(True)
        self.assertIs(w.cfg["workstation"]["free_receipt"], True)

    def test_check_no_cashier_needed(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [{"code": 1, "name": "ООО", "inn": "7400000000", "tax_system": "ОСН"}]
        cfg["kassa"] = {"driver": "emul", "legal_entity": 1}
        cfg.setdefault("workstation", {})["cashier"] = ""
        self.assertFalse([p for p in check(cfg)[0] if "ассир" in p.text])


if __name__ == "__main__":
    unittest.main()
