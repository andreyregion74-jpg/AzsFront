"""Окно «Параметры системы»: раздел «Скидки» (обзор и карточка) и скидки в карточке основания."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from azsfront.ui.settings.pages_discounts import DiscountsPage  # noqa: E402
from azsfront.ui.settings.pages_general import PaymentCard  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from test_stationcfg import new_cfg  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

CASH = "наличные"


def with_discounts(n=2, attach=()):
    cfg = new_cfg()
    cfg["discounts"] = [{"code": c, "name": f"Скидка {c}", "enabled": True,
                         "steps": [{"fuel": "*", "from": "0", "kind": "rub", "value": "1"}]} for c in range(1, n + 1)]
    if attach:
        cfg["payments"][CASH]["discounts"] = list(attach)
    return cfg


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.path.write_text('{"keep": 1}', encoding="utf-8")
        self.wins = []

    def tearDown(self):
        for w in self.wins:
            w.close()
            w.deleteLater()
        self.tmp.cleanup()

    def make(self, cfg=None):
        w = SettingsWindow(None, cfg if cfg is not None else new_cfg(), self.path)
        self.wins.append(w)
        return w

    def node(self, w, node_id):
        return next(w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())
                    if w.tree.topLevelItem(i).data(0, 256) == node_id)

    def kids(self, w, node_id):
        top = self.node(w, node_id)
        return [(top.child(k).data(0, 256), top.child(k).text(0)) for k in range(top.childCount())]


class DiscountsSection(Base):
    def test_tree_node_after_payments(self):
        w = self.make()
        ids = [w.tree.topLevelItem(i).data(0, 256) for i in range(w.tree.topLevelItemCount())]
        self.assertEqual(ids[ids.index("payments") + 1], "discounts")
        self.assertIsInstance(w.pages["discounts"], DiscountsPage)

    def test_add_twice(self):
        w = self.make()
        page = w.pages["discounts"]
        page.add_button.click()
        page.add_button.click()
        self.assertEqual(w.cfg["discounts"], [
            {"code": 1, "name": "Скидка 1", "enabled": True, "steps": []},
            {"code": 2, "name": "Скидка 2", "enabled": True, "steps": []}])
        self.assertEqual([k[0] for k in self.kids(w, "discounts")], ["discount:1", "discount:2"])
        self.assertEqual(page.table.rowCount(), 2)
        self.assertEqual(page.table.item(1, 1).text(), "Скидка 2")

    def test_card_edits(self):
        w = self.make()
        page = w.pages["discounts"]
        page.add_button.click()
        w.open_page("discount:1")
        card = page.card
        self.assertIs(page.stack.currentWidget(), card)
        card.name.setText("Зелёные")
        card.enabled.setChecked(False)
        d = w.cfg["discounts"][0]
        self.assertEqual((d["name"], d["enabled"]), ("Зелёные", False))
        self.assertIn(("discount:1", "Зелёные"), self.kids(w, "discounts"))
        card.add_step_button.click()
        self.assertEqual(d["steps"], [{"fuel": "*", "from": "0", "kind": "rub", "value": ""}])
        fuel = card.table.cellWidget(0, 0)
        fuel.setCurrentIndex(fuel.findText("АИ-92"))
        kind = card.table.cellWidget(0, 2)
        kind.setCurrentIndex(kind.findData("pct"))
        card.table.item(0, 3).setText("3")
        card.table.item(0, 1).setText("20,5")
        self.assertEqual(d["steps"], [{"fuel": "АИ-92", "from": "20,5", "kind": "pct", "value": "3"}])
        card.add_step_button.click()
        card.table.selectRow(0)
        card.delete_step_button.click()
        self.assertEqual(d["steps"], [{"fuel": "*", "from": "0", "kind": "rub", "value": ""}])

    def test_delete_attached_yes(self):
        w = self.make(with_discounts(2, attach=[1, 2]))
        page = w.pages["discounts"]
        w.open_page("discounts")
        page.table.selectRow(0)
        with mock.patch.object(DiscountsPage, "confirm", return_value=True) as ask:
            page.delete_button.click()
        self.assertIn(CASH, ask.call_args[0][0])
        self.assertEqual([d["code"] for d in w.cfg["discounts"]], [2])
        self.assertEqual(w.cfg["payments"][CASH]["discounts"], [2])
        self.assertEqual([k[0] for k in self.kids(w, "discounts")], ["discount:2"])

    def test_delete_attached_no(self):
        w = self.make(with_discounts(2, attach=[1]))
        page = w.pages["discounts"]
        page.table.selectRow(0)
        with mock.patch.object(DiscountsPage, "confirm", return_value=False):
            page.delete_button.click()
        self.assertEqual([d["code"] for d in w.cfg["discounts"]], [1, 2])
        self.assertEqual(w.cfg["payments"][CASH]["discounts"], [1])

    def test_save_with_broken_step_fails(self):
        w = self.make()
        page = w.pages["discounts"]
        page.add_button.click()
        w.open_page("discount:1")
        page.card.add_step_button.click()            # value ""
        w.open_page("control")
        self.assertFalse(w.save())
        self.assertEqual(self.path.read_text(encoding="utf-8"), '{"keep": 1}')
        self.assertIs(w.stack.currentWidget(), page)
        self.assertIs(page.stack.currentWidget(), page.card)
        self.assertIn("Скидка 1", page.error_label.text())
        self.assertFalse(page.error_label.isHidden())

    def test_save_good_discounts(self):
        w = self.make(with_discounts(1, attach=[1]))
        self.assertTrue(w.save())
        out = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(out["discounts"][0]["steps"][0]["value"], "1")
        self.assertEqual(out["payments"][CASH]["discounts"], [1])


class BasisDiscounts(Base):
    def card(self, w, name):
        w.open_page(f"payment:{name}")
        return w.pages["payments"].card

    def listed(self, card):
        return [card.discount_list.item(i).text() for i in range(card.discount_list.count())]

    def test_add_move_remove(self):
        w = self.make(with_discounts(2))
        card = self.card(w, CASH)
        self.assertFalse(card.discount_group.isHidden())
        with mock.patch.object(PaymentCard, "choose_discount", return_value=1) as choose:
            card.discount_add.click()
        self.assertEqual([c for c, _t in choose.call_args[0][1]], [1, 2])
        self.assertEqual(w.cfg["payments"][CASH]["discounts"], [1])
        with mock.patch.object(PaymentCard, "choose_discount", return_value=2) as choose:
            card.discount_add.click()
        self.assertEqual([c for c, _t in choose.call_args[0][1]], [2])
        self.assertEqual(w.cfg["payments"][CASH]["discounts"], [1, 2])
        self.assertEqual(self.listed(card), ["1 — Скидка 1", "2 — Скидка 2"])
        card.discount_list.setCurrentRow(1)
        card.discount_up.click()
        self.assertEqual(w.cfg["payments"][CASH]["discounts"], [2, 1])
        self.assertEqual(card.discount_list.currentRow(), 0)
        card.discount_down.click()
        self.assertEqual(w.cfg["payments"][CASH]["discounts"], [1, 2])
        card.discount_list.setCurrentRow(1)
        card.discount_remove.click()
        self.assertEqual(w.cfg["payments"][CASH]["discounts"], [1])
        self.assertEqual(self.listed(card), ["1 — Скидка 1"])

    def test_cancelled_choice_changes_nothing(self):
        w = self.make(with_discounts(1))
        card = self.card(w, CASH)
        with mock.patch.object(PaymentCard, "choose_discount", return_value=None):
            card.discount_add.click()
        self.assertNotIn("discounts", w.cfg["payments"][CASH])

    def test_nothing_to_add(self):
        w = self.make(with_discounts(1, attach=[1]))
        card = self.card(w, CASH)
        with mock.patch.object(PaymentCard, "choose_discount") as choose:
            card.discount_add.click()
        choose.assert_not_called()
        self.assertFalse(card.error_label.isHidden())
        self.assertIn("Нет неприкреплённых скидок", card.error_label.text())

    def test_tech_group_hidden(self):
        w = self.make(with_discounts(1))
        tech = next(n for n, p in w.cfg["payments"].items() if p.get("tech"))
        self.assertTrue(self.card(w, tech).discount_group.isHidden())
        self.assertFalse(self.card(w, CASH).discount_group.isHidden())

    def test_tick_tech_drops_discounts(self):
        w = self.make(with_discounts(1, attach=[1]))
        card = self.card(w, CASH)
        self.assertEqual(self.listed(card), ["1 — Скидка 1"])
        card.tech.setChecked(True)
        self.assertTrue(w.cfg["payments"][CASH].get("tech"))
        self.assertNotIn("discounts", w.cfg["payments"][CASH])
        self.assertEqual(self.listed(card), [])
        self.assertTrue(card.discount_group.isHidden())
        w.ask_warnings = lambda warns: True
        w.save()
        texts = [p.error_label.text() for p in w.pages.values()]
        self.assertFalse(any("скидк" in t.lower() for t in texts), texts)

    def test_rename_discount_refreshes_basis_list(self):
        w = self.make(with_discounts(1, attach=[1]))
        w.open_page("discount:1")
        w.pages["discounts"].card.name.setText("Зелёные")
        self.assertEqual(self.listed(self.card(w, CASH)), ["1 — Зелёные"])


if __name__ == "__main__":
    unittest.main()
