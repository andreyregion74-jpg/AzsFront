"""Основания оплаты: порядок («Выше»/«Ниже», техотпуск последним), «Скрытое» и «Заблокировано»."""

import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws_helpers import close_ws  # noqa: E402
from azsfront.bases import Basis, default_basis, load_bases, operator_bases  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind, Rejected  # noqa: E402
from azsfront.stationcfg import check, migrate, runtime  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from test_stationcfg import new_cfg  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
CASH, CARD, TECH = "наличные", "банковская карта", "технологический отпуск"
APP = "приложение"


def cfg_with_app() -> dict:
    cfg = new_cfg()
    cfg["payments"] = {CASH: {"short": "НАЛ", "kind": "cash", "default": True},
                       CARD: {"short": "Б/Н", "kind": "cashless"},
                       APP: {"short": "ПРИЛ", "kind": "cashless", "hidden": True},
                       TECH: {"short": "ТЕХ", "tech": True}}
    return migrate(cfg)[0]


class BasesTest(unittest.TestCase):
    def test_flags_and_operator_list(self):
        bases = load_bases(cfg_with_app())
        self.assertEqual([b.name for b in bases], [CASH, CARD, APP, TECH])
        self.assertEqual([b.name for b in operator_bases(bases)], [CASH, CARD, TECH])
        self.assertTrue(next(b for b in bases if b.name == APP).hidden)

    def test_blocked_not_for_operator(self):
        cfg = cfg_with_app()
        cfg["payments"][CARD]["blocked"] = True
        self.assertEqual([b.name for b in operator_bases(load_bases(cfg))], [CASH, TECH])

    def test_default_skips_hidden_default(self):
        bases = [Basis("а", "А", default=True, hidden=True), Basis("б", "Б")]
        self.assertEqual(default_basis(bases).name, "б")
        self.assertEqual(default_basis([Basis("в", "В", default=True)]).name, "в")

    def test_everything_hidden_still_gives_a_list(self):
        bases = [Basis("а", "А", hidden=True), Basis("б", "Б", blocked=True)]
        self.assertEqual(len(operator_bases(bases)), 2)


class StationTest(unittest.TestCase):
    def setUp(self):
        cfg = default_config()
        cfg["payments"]["мобильное"] = {"short": "МОБ", "hidden": True}
        cfg["payments"]["старое"] = {"short": "СТ", "blocked": True}
        self.st = Station(cfg, Journal(":memory:"))
        self.addCleanup(self.st.journal.close)
        self.st.poll_once()

    def test_hidden_basis_works(self):
        order = self.st.preset(self.st.nozzles[0], PresetKind.VOLUME, Decimal("5"), payment="мобильное")
        self.assertEqual(order.payment, "мобильное")

    def test_blocked_basis_refused(self):
        with self.assertRaisesRegex(Rejected, "заблокировано"):
            self.st.preset(self.st.nozzles[0], PresetKind.VOLUME, Decimal("5"), payment="старое")
        self.assertIsNone(self.st.nozzles[0].order)


class CheckTest(unittest.TestCase):
    def problems(self, cfg):
        return [p.text for p in check(cfg)[0]]

    def test_good_config(self):
        self.assertEqual(self.problems(cfg_with_app()), [])

    def test_default_cannot_be_hidden_or_blocked(self):
        for flag in ("hidden", "blocked"):
            cfg = cfg_with_app()
            cfg["payments"][CASH][flag] = True
            self.assertTrue(any("по умолчанию не может быть скрытым" in t for t in self.problems(cfg)), flag)

    def test_needs_one_operator_basis(self):
        cfg = cfg_with_app()
        cfg["payments"][CARD]["blocked"] = True
        cfg["payments"][APP]["hidden"] = True
        cfg["payments"][CASH].pop("default")
        cfg["payments"][CASH]["blocked"] = True
        cfg["payments"][APP]["default"] = True
        self.assertTrue(any("доступное оператору" in t for t in self.problems(cfg)))


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.win = SettingsWindow(None, cfg_with_app(), Path(self.tmp.name) / "config.json")
        self.addCleanup(self.win.deleteLater)
        self.page = self.win.pages["payments"]

    def names(self):
        return list(self.win.cfg["payments"])

    def test_move_up_and_down(self):
        self.page.table.selectRow(1)
        self.page.up_button.click()
        self.assertEqual(self.names(), [CARD, CASH, APP, TECH])
        self.assertEqual(self.page.table.currentRow(), 0)
        self.page.up_button.click()                                   # выше первого некуда
        self.assertEqual(self.names(), [CARD, CASH, APP, TECH])
        self.page.table.selectRow(0)
        self.page.down_button.click()
        self.page.down_button.click()
        self.assertEqual(self.names(), [CASH, APP, CARD, TECH])
        self.assertEqual(self.page.table.item(2, 1).text(), CARD)
        self.assertEqual([c for c, _t in self.win._children_of("payments")],
                         [f"payment:{n}" for n in self.names()])      # дерево — в новом порядке

    def test_move_with_nothing_selected(self):
        self.page.table.clearSelection()
        self.page.table.setCurrentCell(-1, -1)
        self.page.up_button.click()
        self.assertEqual(self.names(), [CASH, CARD, APP, TECH])

    def test_new_basis_goes_before_tech(self):
        self.page.add_button.click()
        self.assertEqual(self.names(), [CASH, CARD, APP, "Новое основание 1", TECH])
        self.page.add_button.click()
        self.assertEqual(self.names()[-1], TECH)
        self.assertEqual(self.page.table.currentRow(), 4)

    def test_new_basis_appended_when_tech_not_last(self):
        self.page.table.selectRow(3)
        self.page.up_button.click()
        self.page.up_button.click()
        self.assertEqual(self.names(), [CASH, TECH, CARD, APP])
        self.page.add_button.click()
        self.assertEqual(self.names(), [CASH, TECH, CARD, APP, "Новое основание 1"])

    def test_state_column(self):
        self.win.cfg["payments"][CARD]["blocked"] = True
        self.page.load(self.win.cfg)
        self.assertEqual([self.page.table.item(r, 4).text() for r in range(4)], ["", "заблокировано", "скрыто", ""])

    def card(self, name):
        self.win.open_page(f"payment:{name}")
        return self.win.pages["payments"].card

    def test_flags_in_card(self):
        card = self.card(APP)
        self.assertTrue(card.hidden.isChecked())
        card.hidden.setChecked(False)
        self.assertNotIn("hidden", self.win.cfg["payments"][APP])
        card.blocked.setChecked(True)
        self.assertTrue(self.win.cfg["payments"][APP]["blocked"])
        card.blocked.setChecked(False)
        self.assertNotIn("blocked", self.win.cfg["payments"][APP])

    def test_default_basis_cannot_be_hidden(self):
        card = self.card(CASH)
        card.hidden.setChecked(True)
        self.assertNotIn("hidden", self.win.cfg["payments"][CASH])
        self.assertFalse(card.hidden.isChecked())
        self.assertFalse(card.error_label.isHidden())
        card.blocked.setChecked(True)
        self.assertNotIn("blocked", self.win.cfg["payments"][CASH])

    def test_hidden_basis_cannot_become_default(self):
        card = self.card(APP)
        card.default.setChecked(True)
        self.assertNotIn("default", self.win.cfg["payments"][APP])
        self.assertTrue(self.win.cfg["payments"][CASH]["default"])

    def test_tech_may_be_hidden(self):
        card = self.card(TECH)
        card.hidden.setChecked(True)
        self.assertTrue(self.win.cfg["payments"][TECH]["hidden"])


class WorkstationTest(unittest.TestCase):
    def test_operator_sees_neither_hidden_nor_blocked(self):
        cfg = runtime(cfg_with_app())
        cfg["payments"]["старое"] = {"short": "СТ", "blocked": True, "kind": "cash"}
        journal = Journal(":memory:")
        self.addCleanup(journal.close)
        st = Station(cfg, journal)
        w = Workstation(st, cfg, journal)
        self.addCleanup(close_ws, w)
        st.poll_once()
        w._open_basis(1, st.nozzles[:1], None, False)
        dlg = w.basis_dialog
        self.addCleanup(dlg.reject)
        self.assertEqual([b.name for b in dlg.bases], [CASH, CARD, TECH])
        self.assertEqual(dlg.chosen.name, CASH)
        self.assertEqual(len(w.bases), 5)                    # а у самого рабочего места — все основания для отчётов


if __name__ == "__main__":
    unittest.main()
