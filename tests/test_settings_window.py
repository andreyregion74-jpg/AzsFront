"""Окно «Параметры системы»: дерево категорий, серые разделы, предупреждения перевода."""

import json
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton  # noqa: E402

from azsfront.controller import default_config  # noqa: E402
from azsfront.stationcfg import check  # noqa: E402
from azsfront.ui.settings.common import DEFAULT_PORT, Page  # noqa: E402
from azsfront.ui.settings.pages_devices import ProtocolDialog  # noqa: E402
from azsfront.ui.settings.window import TREE, SettingsWindow  # noqa: E402
from test_stationcfg import new_cfg, user_like_config  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


class FakePage(Page):
    def __init__(self, page_id, kids=()):
        super().__init__(page_id, page_id)
        self.kids = list(kids)
        self.selected = None
        self.loaded = 0

    def tree_children(self):
        return self.kids

    def select_child(self, child_id):
        self.selected = child_id

    def load(self, cfg):
        self.loaded += 1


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
        w = SettingsWindow(None, cfg if cfg is not None else default_config(), self.path)
        self.wins.append(w)
        return w

    def top(self, w):
        return [w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())]


class Window(Base):
    def test_tree_has_category_order(self):
        w = self.make()
        self.assertEqual([i.text(0) for i in self.top(w)], [t[1] for t in TREE])
        self.assertEqual(w.windowTitle(), "Параметры системы")

    def test_grey_page_says_module(self):
        w = self.make()
        w.open_page("shop")
        texts = [x.text() for x in w.stack.currentWidget().findChildren(QLabel)]
        self.assertTrue(any("Будет с модулем Магазин" in t for t in texts), texts)
        item = next(i for i in self.top(w) if i.data(0, 256) == "shop")
        self.assertFalse(item.font(0).bold())
        self.assertNotEqual(item.foreground(0).color().name(), self.top(w)[0].foreground(0).color().name())

    def test_migrate_warning_shown(self):
        w = self.make(user_like_config())
        self.assertTrue(w.migrate_warnings)
        self.assertIn("0.00", w.warning_label.text())
        self.assertFalse(w.warning_label.isHidden())

    def test_no_warning_for_new_config(self):
        w = self.make(new_cfg())
        self.assertTrue(w.warning_label.isHidden())

    def test_cancel_writes_nothing(self):
        w = self.make()
        before = self.path.read_bytes()
        next(b for b in w.findChildren(QPushButton) if b.text() == "Отмена").click()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(w.result(), 0)

    def test_minimum_size(self):
        w = self.make()
        self.assertGreaterEqual(w.minimumWidth(), 1024)
        self.assertGreaterEqual(w.minimumHeight(), 768)

    def test_default_children(self):
        w = self.make()
        dev = next(i for i in self.top(w) if i.data(0, 256) == "devices")
        ids = [dev.child(k).data(0, 256) for k in range(dev.childCount())]
        self.assertEqual(ids[0], "line:0")
        self.assertNotIn("cashbox", ids)                    # кассы нет — узла нет; добавляется на странице «Устройства»
        w.cfg["kassa"] = {"driver": "emul"}
        w.rebuild_tree()
        dev = next(i for i in self.top(w) if i.data(0, 256) == "devices")
        self.assertEqual(dev.child(dev.childCount() - 1).data(0, 256), "cashbox")
        pumps = next(i for i in self.top(w) if i.data(0, 256) == "pumps")
        self.assertEqual(pumps.child(0).data(0, 256), f"pump:{w.cfg['pumps'][0]['number']}")

    def test_registered_page_children_and_select(self):
        w = self.make()
        page = FakePage("fuel", [("fuel:a", "Узел А")])
        w.register(page)
        self.assertIs(w.stack.widget(w.stack.indexOf(page)), page)
        fuel = next(i for i in self.top(w) if i.data(0, 256) == "fuel")
        self.assertEqual(fuel.child(0).text(0), "Узел А")
        w.open_page("fuel:a")
        self.assertIs(w.stack.currentWidget(), page)
        self.assertEqual(page.selected, "fuel:a")

    def test_changed_reloads_other_pages_and_rebuilds_tree(self):
        w = self.make()
        a, b = FakePage("fuel"), FakePage("tanks")
        w.register(a)
        w.register(b)
        la, lb = a.loaded, b.loaded
        a.kids = [("fuel:x", "Х")]
        a.changed.emit()
        self.assertEqual((a.loaded, b.loaded), (la, lb + 1))
        fuel = next(i for i in self.top(w) if i.data(0, 256) == "fuel")
        self.assertEqual(fuel.childCount(), 1)

    def test_show_error_highlights_field(self):
        from PySide6.QtWidgets import QLineEdit
        p = Page("x", "Х")
        p.fields = {"name": QLineEdit(p)}
        p.show_error("Плохо", "name")
        self.assertEqual(p.error_label.text(), "Плохо")
        self.assertIn("border", p.fields["name"].styleSheet())
        p.clear_error()
        self.assertEqual(p.fields["name"].styleSheet(), "")


def type_text(widget, text):
    """Набор по символу настоящими событиями клавиш (QTest.keyClicks на кириллице падает в offscreen)."""
    for ch in text:
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            app.sendEvent(widget, QKeyEvent(kind, 0, Qt.NoModifier, ch))


def find_row(table, text, col=0):
    return next(r for r in range(table.rowCount()) if table.item(r, col) and table.item(r, col).text() == text)


class GeneralPages(Base):
    def combo_set(self, combo, data):
        combo.setCurrentIndex(combo.findData(data))

    def test_pages_without_children_do_not_break_tree(self):
        w = self.make()
        ctl = next(i for i in self.top(w) if i.data(0, 256) == "control")
        self.assertEqual(ctl.childCount(), 0)

    def test_control_roundtrip(self):
        w = self.make()
        w.open_page("control")
        page = w.pages["control"]
        self.combo_set(page.start_mode, "auto")
        page.liters_confirm.setValue(200)
        self.combo_set(page.money_rounding, "up")
        page.money_confirm.setValue(7000)
        page.pick_lifted_fuel.setChecked(False)
        self.combo_set(page.close_confirm, "always")
        page.poll_interval.setValue(0.5)
        ws = w.cfg["workstation"]
        self.assertEqual((ws["start_mode"], ws["liters_confirm"], ws["money_rounding"], ws["money_confirm"],
                          ws["pick_lifted_fuel"]), ("auto", 200, "up", 7000, False))
        self.assertEqual((w.cfg["close_confirm"], w.cfg["poll_interval"]), ("always", 0.5))

    def test_control_columns_roundtrip(self):
        cfg = new_cfg()
        cfg["columns"] = 6
        w = self.make(cfg)
        page = w.pages["control"]
        self.assertEqual((page.columns.minimum(), page.columns.maximum(), page.columns.value()), (1, 8, 6))
        page.columns.setValue(3)
        self.assertEqual(w.cfg["columns"], 3)
        self.assertTrue(w.save())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["columns"], 3)
        self.assertEqual(self.make(new_cfg()).pages["control"].columns.value(), 4)    # по умолчанию, как в gui

    def test_control_defaults_and_load_does_not_change(self):
        w = self.make()
        page = w.pages["control"]
        fired = []
        page.changed.connect(lambda: fired.append(1))
        page.load(w.cfg)
        self.assertEqual(fired, [])
        self.assertEqual((page.money_confirm.value(), page.money_rounding.currentData(),
                          page.pick_lifted_fuel.isChecked()), (5000, "down", True))

    def test_reports_dir_browse(self):
        w = self.make()
        page = w.pages["control"]
        self.assertEqual(page.btn_browse.text(), "Обзор…")
        labels = [x.text() for x in page.findChildren(QLabel)]
        self.assertIn("Папка отчётов", labels)
        asked = []

        def pick(parent, start):
            asked.append(start)
            return "C:/x/rep"
        with mock.patch.object(type(page), "choose_dir", staticmethod(pick)):
            page.btn_browse.click()
        self.assertEqual(page.reports_dir.text(), "C:/x/rep")
        self.assertEqual(w.cfg["shift"]["reports_dir"], "C:/x/rep")
        self.assertEqual(len(asked), 1)
        self.assertTrue(Path(asked[0]).is_absolute())            # относительная папка — от папки config.json
        self.assertEqual(Path(asked[0]), Path(self.tmp.name) / "data" / "reports")

    def test_reports_dir_browse_cancel_keeps_value(self):
        w = self.make()
        page = w.pages["control"]
        page.reports_dir.setText("data/rep2")
        with mock.patch.object(type(page), "choose_dir", staticmethod(lambda parent, start: "")):
            page.btn_browse.click()
        self.assertEqual(page.reports_dir.text(), "data/rep2")
        self.assertEqual(w.cfg["shift"]["reports_dir"], "data/rep2")

    def test_requisites_edit(self):
        w = self.make()
        page = w.pages["requisites"]
        page.station.setText("АЗС Север")
        page.station_no.setText("12")
        self.assertEqual((w.cfg["station"], w.cfg["station_no"]), ("АЗС Север", "12"))
        page.add_button.click()
        self.assertEqual(len(w.cfg["legal_entities"]), 1)
        self.assertEqual(w.cfg["legal_entities"][0]["code"], 1)
        page.table.item(0, 1).setText("ООО Ромашка")
        page.table.item(0, 2).setText("7400000000")
        page.table.cellWidget(0, 3).setCurrentIndex(1)
        e = w.cfg["legal_entities"][0]
        self.assertEqual((e["name"], e["inn"], e["tax_system"]), ("ООО Ромашка", "7400000000", "УСН доход"))

    def test_legal_entity_in_use_cannot_be_deleted(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [{"code": 1, "name": "ООО", "inn": "1", "tax_system": "ОСН"}]
        cfg["fuels"][0]["legal_entity"] = 1
        marka = cfg["fuels"][0]["name"]
        w = self.make(cfg)
        page = w.pages["requisites"]
        page.table.selectRow(0)
        page.delete_button.click()
        self.assertEqual(len(w.cfg["legal_entities"]), 1)
        self.assertIn(marka, page.error_label.text())
        self.assertFalse(page.error_label.isHidden())
        page.table.item(0, 1).setText("ООО2")                   # правка снимает красную подпись
        self.assertTrue(page.error_label.isHidden())

    def test_legal_entity_unused_deleted(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [{"code": 1, "name": "ООО", "inn": "1", "tax_system": "ОСН"}]
        w = self.make(cfg)
        page = w.pages["requisites"]
        page.table.selectRow(0)
        page.delete_button.click()
        self.assertEqual(w.cfg["legal_entities"], [])

    def basis_card(self, w, name):
        w.open_page(f"payment:{name}")
        return w.pages["payments"].card

    def test_add_basis_and_list(self):
        w = self.make()
        page = w.pages["payments"]
        n = len(w.cfg["payments"])
        page.add_button.click()
        self.assertEqual(len(w.cfg["payments"]), n + 1)
        self.assertIn("Новое основание 1", w.cfg["payments"])
        self.assertEqual(page.table.rowCount(), n + 1)
        node = next(i for i in self.top(w) if i.data(0, 256) == "payments")
        self.assertEqual(node.childCount(), n + 1)

    def test_tech_basis_cannot_be_deleted(self):
        w = self.make()
        page = w.pages["payments"]
        before = list(w.cfg["payments"])
        page.table.selectRow(find_row(page.table, "технологический отпуск", 1))
        page.delete_button.click()
        self.assertEqual(list(w.cfg["payments"]), before)
        self.assertEqual(page.error_label.text(), "Технологический отпуск удалить нельзя")

    def test_delete_basis(self):
        w = self.make()
        page = w.pages["payments"]
        page.add_button.click()
        page.table.selectRow(find_row(page.table, "Новое основание 1", 1))
        page.delete_button.click()
        self.assertNotIn("Новое основание 1", w.cfg["payments"])

    def test_default_moves_between_cards(self):
        w = self.make()
        pays = w.cfg["payments"]
        other = next(n for n, p in pays.items() if not p.get("tech") and not p.get("default"))
        old = next(n for n, p in pays.items() if p.get("default"))
        card = self.basis_card(w, other)
        card.default.setChecked(True)
        self.assertTrue(pays[other]["default"])
        self.assertFalse(pays[old].get("default"))
        self.assertEqual(sum(1 for p in pays.values() if p.get("default")), 1)

    def test_default_and_tech_exclusive_in_card(self):
        w = self.make()
        pays = w.cfg["payments"]
        old = next(n for n, p in pays.items() if p.get("default"))
        card = self.basis_card(w, old)
        card.tech.setChecked(True)
        self.assertTrue(pays[old]["tech"])
        self.assertFalse(pays[old].get("default"))
        self.assertFalse(card.default.isChecked())
        self.assertEqual(sum(1 for p in pays.values() if p.get("default")), 1)    # «по умолчанию» перешло
        self.assertEqual(sum(1 for p in pays.values() if p.get("tech")), 1)
        card.default.setChecked(True)                           # у тех. отпуска «по умолчанию» нельзя
        self.assertFalse(card.default.isChecked())
        self.assertTrue(card.tech.isChecked())
        self.assertTrue(pays[old]["tech"])
        self.assertFalse(pays[old].get("default"))
        self.assertEqual(card.error_label.text(), "Технологический отпуск не может быть основанием по умолчанию")

    def test_delete_default_hands_default_to_first_remaining(self):
        w = self.make()
        pays = w.cfg["payments"]
        page = w.pages["payments"]
        old = next(n for n, p in pays.items() if p.get("default"))
        heir = next(n for n in pays if n != old and not pays[n].get("tech"))
        page.table.selectRow(find_row(page.table, old, 1))
        page.delete_button.click()
        self.assertNotIn(old, pays)
        self.assertTrue(pays[heir]["default"])
        self.assertEqual(sum(1 for p in pays.values() if p.get("default")), 1)

    def test_last_non_tech_basis_cannot_be_deleted(self):
        w = self.make()
        pays = w.cfg["payments"]
        for n in [n for n, p in pays.items() if not p.get("tech")][1:]:
            del pays[n]
        w.pages["payments"].load(w.cfg)
        page = w.pages["payments"]
        names = list(pays)
        page.table.selectRow(find_row(page.table, names[0], 1))
        page.delete_button.click()
        self.assertEqual(list(pays), names)
        self.assertFalse(page.error_label.isHidden())

    def test_tick_tech_on_other_card_moves_tech_and_default(self):
        w = self.make()
        pays = w.cfg["payments"]
        names = list(pays)
        old_tech = next(n for n, p in pays.items() if p.get("tech"))
        old_def = next(n for n, p in pays.items() if p.get("default"))
        card = self.basis_card(w, old_def)
        card.tech.setChecked(True)
        self.assertFalse(pays[old_tech].get("tech"))
        heir = next(n for n in names if n != old_def and not pays[n].get("tech"))
        self.assertTrue(pays[heir]["default"])
        self.assertEqual([n for n, p in pays.items() if p.get("tech")], [old_def])

    def test_rename_keeps_flags_and_current_node(self):
        w = self.make()
        old = next(n for n, p in w.cfg["payments"].items() if p.get("default"))
        card = self.basis_card(w, old)
        card.name.setText("Нал")
        card.name.editingFinished.emit()
        p = w.cfg["payments"]["Нал"]
        self.assertTrue(p["default"])
        self.assertEqual(w.tree.currentItem().data(0, 256), "payment:Нал")
        self.assertTrue(card.default.isChecked())

    def test_legal_entity_code_change_updates_fuels(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [{"code": 1, "name": "ООО", "inn": "1", "tax_system": "ОСН"}]
        cfg["fuels"][0]["legal_entity"] = 1
        w = self.make(cfg)
        w.pages["requisites"].table.item(0, 0).setText("5")
        self.assertEqual(w.cfg["legal_entities"][0]["code"], 5)
        self.assertEqual(w.cfg["fuels"][0]["legal_entity"], 5)

    def test_rename_basis_updates_tree(self):
        w = self.make()
        old = next(n for n, p in w.cfg["payments"].items() if not p.get("tech") and not p.get("default"))
        order = list(w.cfg["payments"])
        card = self.basis_card(w, old)
        card.name.setText("Топливная карта")
        card.name.editingFinished.emit()
        self.assertNotIn(old, w.cfg["payments"])
        self.assertEqual(list(w.cfg["payments"]), [("Топливная карта" if n == old else n) for n in order])
        node = next(i for i in self.top(w) if i.data(0, 256) == "payments")
        ids = [node.child(k).data(0, 256) for k in range(node.childCount())]
        self.assertIn("payment:Топливная карта", ids)
        self.assertNotIn(f"payment:{old}", ids)

    def test_rename_to_duplicate_rejected(self):
        w = self.make()
        names = list(w.cfg["payments"])
        card = self.basis_card(w, names[1])
        card.name.setText(names[0])
        card.name.editingFinished.emit()
        self.assertEqual(list(w.cfg["payments"]), names)
        self.assertFalse(card.error_label.isHidden())
        self.assertEqual(card.name.text(), names[1])

    def test_card_fields_roundtrip(self):
        w = self.make()
        name = next(n for n, p in w.cfg["payments"].items() if not p.get("tech") and not p.get("default"))
        card = self.basis_card(w, name)
        card.short.setText("КАР")
        card.code.setText("77")
        card.kind.setCurrentIndex(card.kind.findData("cashless"))
        card.fuel.setChecked(False)
        card.goods.setChecked(False)
        self.combo_set(card.close_confirm, "never")
        p = w.cfg["payments"][name]
        self.assertEqual((p["short"], p["code"], p["kind"], p["fuel"], p["goods"], p["close_confirm"]),
                         ("КАР", "77", "cashless", False, False, "never"))
        self.combo_set(card.close_confirm, "")
        self.assertNotIn("close_confirm", w.cfg["payments"][name])

    def test_close_timeout(self):
        w = self.make()
        name = next(n for n, p in w.cfg["payments"].items() if not p.get("tech") and not p.get("default"))
        card, p = self.basis_card(w, name), w.cfg["payments"][name]
        self.assertFalse(card.close_auto.isChecked())
        self.assertFalse(card.close_timeout.isEnabled())
        self.assertNotIn("close_timeout", p)
        card.close_auto.setChecked(True)
        self.assertEqual(p["close_timeout"], 30)
        card.close_timeout.setValue(0)
        self.assertEqual(p["close_timeout"], 0)
        card.show_basis(name)
        self.assertTrue(card.close_auto.isChecked())
        self.assertEqual(card.close_timeout.value(), 0)
        card.postpay.setChecked(True)                       # у постоплаты ожидания нет
        self.assertFalse(card.close_auto.isEnabled())
        card.postpay.setChecked(False)
        card.close_auto.setChecked(False)
        self.assertNotIn("close_timeout", p)
        tech = next(n for n, x in w.cfg["payments"].items() if x.get("tech"))
        self.assertFalse(self.basis_card(w, tech).close_auto.isEnabled())

    def test_close_timeout_checked(self):
        for value, bad in ((0, False), (600, False), (601, True), (-1, True), ("30", True), (True, True)):
            cfg = new_cfg()
            cfg["payments"]["наличные"]["close_timeout"] = value
            found = [x.page for x in check(cfg)[0] if x.field == "close_timeout"]
            self.assertEqual(found, ["payment:наличные"] if bad else [], value)


class FuelTanks(Base):
    def make_cfg(self):
        cfg = new_cfg()
        cfg["tanks"][0]["since"] = "2026-10-01T08:00:00"
        cfg["tanks"][0]["low"] = 500
        cfg["tanks"][0]["custom"] = "x"
        cfg["levelgauges"] = [{"name": "У1", "tanks": [{"tank": 1}]}]
        return cfg

    def test_fuel_rename_updates_tanks(self):
        w = self.make(self.make_cfg())
        page = w.pages["fuel"]
        old = w.cfg["fuels"][0]["name"]
        page.table.item(0, page.COL_NAME).setText("АИ-92 Экто")
        self.assertEqual(w.cfg["fuels"][0]["name"], "АИ-92 Экто")
        self.assertEqual([t["fuel"] for t in w.cfg["tanks"] if t["number"] == 1], ["АИ-92 Экто"])
        self.assertFalse(any(t["fuel"] == old for t in w.cfg["tanks"]))

    def test_tank_on_gauge_cannot_be_deleted(self):
        cfg = self.make_cfg()
        cfg["tanks"].append({"number": 9, "fuel": cfg["tanks"][0]["fuel"], "capacity": 1000, "volume": None})
        cfg["levelgauges"] = [{"name": "У1", "type": "math", "tanks": [{"tank": 9, "probe": 1}]}]
        w = self.make(cfg)
        page = w.pages["tanks"]
        row = find_row(page.table, "9")
        count = len(w.cfg["tanks"])
        page.table.selectRow(row)
        page.delete_button.click()
        self.assertEqual(len(w.cfg["tanks"]), count)
        self.assertEqual(page.error_label.text(), "Резервуар подключён к уровнемеру У1")

    def test_fuel_in_tank_cannot_be_deleted(self):
        w = self.make(self.make_cfg())
        page = w.pages["fuel"]
        count = len(w.cfg["fuels"])
        page.table.selectRow(1)
        page.delete_button.click()
        self.assertEqual(len(w.cfg["fuels"]), count)
        self.assertEqual(page.error_label.text(), "Марка используется в резервуаре 2")
        page.table.item(1, page.COL_DESC).setText("x")          # правка снимает ошибку
        self.assertTrue(page.error_label.isHidden())

    def test_fuel_not_in_tank_deleted(self):
        w = self.make(self.make_cfg())
        page = w.pages["fuel"]
        page.add_button.click()
        count = len(w.cfg["fuels"])
        page.table.selectRow(count - 1)
        page.delete_button.click()
        self.assertEqual(len(w.cfg["fuels"]), count - 1)

    def test_kwh_sets_service_subject(self):
        w = self.make(self.make_cfg())
        page = w.pages["fuel"]
        page.unit_box(0).setCurrentIndex(page.unit_box(0).findText("кВт·ч"))
        self.assertEqual((w.cfg["fuels"][0]["unit"], w.cfg["fuels"][0]["subject"]), ("кВт·ч", "услуга"))
        page.unit_box(0).setCurrentIndex(page.unit_box(0).findText("л"))
        self.assertEqual(w.cfg["fuels"][0]["subject"], "подакцизный товар")
        # вручную выбранный признак не трогаем
        box = page.subject_box(1)
        box.setCurrentIndex(box.findText("товар"))
        page.unit_box(1).setCurrentIndex(page.unit_box(1).findText("кВт·ч"))
        self.assertEqual(w.cfg["fuels"][1]["subject"], "товар")

    def test_new_fuel_code_equals_no(self):
        w = self.make(self.make_cfg())
        page = w.pages["fuel"]
        top = max(f["no"] for f in w.cfg["fuels"])
        page.add_button.click()
        f = w.cfg["fuels"][-1]
        self.assertEqual((f["no"], f["code"]), (top + 1, top + 1))
        self.assertEqual((f["unit"], f["subject"], f["section"]), ("л", "подакцизный товар", 1))

    def test_fuel_price_comma_and_bad_value(self):
        w = self.make(self.make_cfg())
        page = w.pages["fuel"]
        page.table.item(0, page.COL_PRICE).setText("62,5")
        self.assertEqual(w.cfg["fuels"][0]["price"], "62.50")
        page.table.item(0, page.COL_PRICE).setText("abc")
        self.assertEqual(w.cfg["fuels"][0]["price"], "62.50")
        self.assertFalse(page.error_label.isHidden())
        self.assertEqual(page.table.item(0, page.COL_PRICE).text(), "62.50")

    def test_fuel_huge_price_is_rejected_not_crash(self):
        w = self.make(self.make_cfg())
        page = w.pages["fuel"]
        for bad in ("1e40", "1e999999", "99999999999999999999999999999999999999999"):
            page.table.item(0, page.COL_PRICE).setText(bad)
            self.assertFalse(page.error_label.isHidden(), bad)
            self.assertEqual(page.table.item(0, page.COL_PRICE).text(), w.cfg["fuels"][0]["price"])
            self.assertLess(Decimal(w.cfg["fuels"][0]["price"]), Decimal("1e20"), bad)

    def test_fuel_legal_entity_choice_and_load_silent(self):
        cfg = self.make_cfg()
        cfg["legal_entities"] = [{"code": 5, "name": "ООО", "inn": "1", "tax_system": "ОСН"}]
        w = self.make(cfg)
        page = w.pages["fuel"]
        fired = []
        page.changed.connect(lambda: fired.append(1))
        page.load(w.cfg)
        self.assertEqual(fired, [])
        box = page.table.cellWidget(0, page.COL_ENTITY)
        box.setCurrentIndex(box.findData(5))
        self.assertEqual(w.cfg["fuels"][0]["legal_entity"], 5)
        box.setCurrentIndex(box.findData(None))
        self.assertIsNone(w.cfg["fuels"][0]["legal_entity"])

    def test_tank_renumber_updates_nozzles_and_gauges(self):
        w = self.make(self.make_cfg())
        page = w.pages["tanks"]
        page.table.item(0, page.COL_NO).setText("7")
        self.assertEqual(w.cfg["tanks"][0]["number"], 7)
        used = [n["tank"] for p in w.cfg["pumps"] for n in p["nozzles"]]
        self.assertNotIn(1, used)
        self.assertIn(7, used)
        self.assertEqual(w.cfg["levelgauges"][0]["tanks"][0]["tank"], 7)

    def test_tank_renumber_duplicate_rejected(self):
        w = self.make(self.make_cfg())
        page = w.pages["tanks"]
        page.table.item(0, page.COL_NO).setText("2")
        self.assertEqual(w.cfg["tanks"][0]["number"], 1)
        self.assertFalse(page.error_label.isHidden())

    def test_tank_with_nozzle_cannot_be_deleted(self):
        w = self.make(self.make_cfg())
        page = w.pages["tanks"]
        count = len(w.cfg["tanks"])
        page.table.selectRow(0)
        page.delete_button.click()
        self.assertEqual(len(w.cfg["tanks"]), count)
        self.assertEqual(page.error_label.text(), "Резервуар подключён к ТРК 1, пистолет 1")

    def test_tank_without_nozzle_deleted_and_new_tank(self):
        w = self.make(self.make_cfg())
        page = w.pages["tanks"]
        page.add_button.click()
        t = w.cfg["tanks"][-1]
        self.assertEqual(t["number"], 4)
        self.assertEqual(t["fuel"], w.cfg["fuels"][0]["name"])
        page.table.selectRow(len(w.cfg["tanks"]) - 1)
        page.delete_button.click()
        self.assertEqual(len(w.cfg["tanks"]), 3)

    def test_tank_keeps_volume_since_low(self):
        w = self.make(self.make_cfg())
        page = w.pages["tanks"]
        page.table.item(0, page.COL_CAPACITY).setText("12000")
        page.table.item(0, page.COL_HEIGHT).setText("2500")
        page.table.item(0, page.COL_DEAD_MM).setText("100")
        page.table.item(0, page.COL_DEAD_L).setText("150")
        page.table.item(0, page.COL_PIPE).setText("30")
        box = page.table.cellWidget(0, page.COL_FUEL)
        box.setCurrentIndex(box.findText(w.cfg["fuels"][1]["name"]))
        t = w.cfg["tanks"][0]
        self.assertEqual((t["capacity"], t["height_mm"], t["dead_mm"], t["dead_l"], t["pipe_l"]),
                         (12000, 2500, 100, 150, 30))
        self.assertEqual(t["fuel"], w.cfg["fuels"][1]["name"])
        self.assertEqual((t["volume"], t["since"], t["low"], t["custom"]),
                         (6500, "2026-10-01T08:00:00", 500, "x"))

    def test_tank_opening_volume_sets_since(self):
        cfg = self.make_cfg()
        cfg["tanks"][1]["volume"] = None
        cfg["tanks"][1].pop("since", None)
        w = self.make(cfg)
        page = w.pages["tanks"]
        self.assertEqual(page.table.item(1, page.COL_VOLUME).text(), "")
        page.table.item(1, page.COL_VOLUME).setText("5000")
        t = w.cfg["tanks"][1]
        self.assertEqual(Decimal(str(t["volume"])), 5000)
        self.assertRegex(t["since"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
        page.table.item(1, page.COL_VOLUME).setText("")
        self.assertIsNone(w.cfg["tanks"][1]["volume"])

    def test_tank_load_silent_and_grey_blocks(self):
        w = self.make(self.make_cfg())
        page = w.pages["tanks"]
        fired = []
        page.changed.connect(lambda: fired.append(1))
        page.load(w.cfg)
        self.assertEqual(fired, [])
        self.assertFalse(page.calibration_button.isEnabled())
        texts = [x.text() for x in page.findChildren(QLabel)]
        self.assertTrue(any("Блокировки по тревогам и утечки — позже" in t for t in texts), texts)
        self.assertEqual(page.table.item(0, page.COL_VOLUME).text(), "6500")


class Pumps(Base):
    def make_cfg(self):
        return new_cfg()

    def page(self, w):
        w.open_page("pumps")
        return w.pages["pumps"]

    def test_nozzle_shows_fuel_and_price_from_tank(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.select(1)
        box = page.nozzle_table.cellWidget(0, page.N_TANK)
        box.setCurrentIndex(box.findData(2))
        self.assertEqual(w.cfg["pumps"][0]["nozzles"][0]["tank"], 2)
        fuel2 = next(f for f in w.cfg["fuels"] if f["name"] == w.cfg["tanks"][1]["fuel"])
        self.assertEqual(page.nozzle_table.item(0, page.N_FUEL).text(), fuel2["name"])
        self.assertEqual(page.nozzle_table.item(0, page.N_PRICE).text(), fuel2["price"])
        for col in (page.N_FUEL, page.N_PRICE):
            self.assertFalse(page.nozzle_table.item(0, col).flags() & Qt.ItemIsEditable)
        self.assertEqual(box.itemText(box.findData(2)), f"2 — {w.cfg['tanks'][1]['fuel']}")

    def test_pump_renumber_updates_line(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.pump_table.item(0, page.P_NO).setText("7")
        self.assertEqual(w.cfg["pumps"][0]["number"], 7)
        self.assertIn(7, [lp["pump"] for lp in w.cfg["lines"][0]["pumps"]])
        self.assertNotIn(1, [lp["pump"] for lp in w.cfg["lines"][0]["pumps"]])
        self.assertIn("ТРК 7", [t for _i, t in page.tree_children()])

    def test_pump_renumber_duplicate_rejected(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.pump_table.item(0, page.P_NO).setText("2")
        self.assertEqual(w.cfg["pumps"][0]["number"], 1)
        self.assertFalse(page.error_label.isHidden())
        self.assertEqual(page.pump_table.item(0, page.P_NO).text(), "1")

    def test_delete_pump_removes_from_line(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.pump_table.selectRow(0)
        with mock.patch.object(Page, "ask_delete", return_value=True) as ask:
            page.delete_pump_button.click()
        self.assertIn("ТРК 1", ask.call_args.args[0])
        self.assertEqual([p["number"] for p in w.cfg["pumps"]], [2, 3])
        self.assertNotIn(1, [lp["pump"] for ln in w.cfg["lines"] for lp in ln["pumps"]])

    def test_delete_pump_declined_keeps_it(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.pump_table.selectRow(0)
        with mock.patch.object(Page, "ask_delete", return_value=False):
            page.delete_pump_button.click()
        self.assertEqual([p["number"] for p in w.cfg["pumps"]], [1, 2, 3])
        self.assertIn(1, [lp["pump"] for ln in w.cfg["lines"] for lp in ln["pumps"]])

    def test_ask_delete_default_uses_messagebox(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as q:
            self.assertTrue(page.ask_delete("ТРК 1"))
        self.assertIn("Удалить ТРК 1?", q.call_args.args[2])
        self.assertIn("без сохранения", q.call_args.args[2])
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            self.assertFalse(page.ask_delete("ТРК 1"))

    def test_add_pump_next_number_one_nozzle_no_tank(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.add_pump_button.click()
        p = w.cfg["pumps"][-1]
        self.assertEqual(p["number"], 4)
        self.assertEqual(len(p["nozzles"]), 1)
        self.assertIsNone(p["nozzles"][0]["tank"])

    def test_tree_node_selects_pump(self):
        w = self.make(self.make_cfg())
        w.open_page("pump:2")
        page = w.pages["pumps"]
        self.assertIs(w.stack.currentWidget(), page)
        self.assertEqual(page.current_pump()["number"], 2)
        self.assertEqual(page.nozzle_title.text(), "Пистолеты ТРК 2")

    def test_line_column_read_only(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        self.assertFalse(page.pump_table.item(0, page.P_LINE).flags() & Qt.ItemIsEditable)
        self.assertEqual(page.pump_table.item(0, page.P_LINE).text(), w.cfg["lines"][0]["name"])
        self.assertFalse(page.pump_table.item(0, page.P_COUNT).flags() & Qt.ItemIsEditable)
        w.cfg["pumps"].append({"number": 9, "postpay": False, "nozzles": []})
        page.load(w.cfg)
        self.assertEqual(page.pump_table.item(3, page.P_LINE).text(), "—")

    def test_add_nozzle_gets_line_address_and_delete_removes(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.select(1)
        page.add_nozzle_button.click()
        self.assertEqual([n["number"] for n in w.cfg["pumps"][0]["nozzles"]], [1, 2, 3])
        addrs = w.cfg["lines"][0]["pumps"][0]["addresses"]
        self.assertEqual(set(addrs), {"1", "2", "3"})
        all_addrs = [a for lp in w.cfg["lines"][0]["pumps"] for a in lp["addresses"].values()]
        self.assertEqual(len(all_addrs), len(set(all_addrs)))
        page.nozzle_table.selectRow(2)
        page.delete_nozzle_button.click()
        self.assertNotIn("3", w.cfg["lines"][0]["pumps"][0]["addresses"])
        self.assertEqual(len(w.cfg["pumps"][0]["nozzles"]), 2)

    def test_nozzle_renumber_moves_address_and_rejects_duplicate(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.select(1)
        page.nozzle_table.item(1, page.N_NO).setText("5")
        self.assertEqual(w.cfg["pumps"][0]["nozzles"][1]["number"], 5)
        self.assertEqual(w.cfg["lines"][0]["pumps"][0]["addresses"], {"1": 1, "5": 2})
        page.nozzle_table.item(1, page.N_NO).setText("1")
        self.assertEqual(w.cfg["pumps"][0]["nozzles"][1]["number"], 5)
        self.assertFalse(page.error_label.isHidden())

    def test_forbidden_and_postpay_checks(self):
        w = self.make(self.make_cfg())
        page = self.page(w)
        page.select(1)
        page.nozzle_table.item(0, page.N_FORBIDDEN).setCheckState(Qt.Checked)
        self.assertTrue(w.cfg["pumps"][0]["nozzles"][0]["forbidden"])
        page.pump_table.item(0, page.P_POSTPAY).setCheckState(Qt.Checked)
        self.assertTrue(w.cfg["pumps"][0]["postpay"])

    def test_pumps_load_silent(self):
        w = self.make(self.make_cfg())
        page = w.pages["pumps"]
        got = []
        page.changed.connect(lambda: got.append(1))
        page.load(w.cfg)
        self.assertEqual(got, [])


class Devices(Base):
    def lines_cfg(self):
        cfg = new_cfg()
        cfg["lines"] = [{"name": "Линия 1", "protocol": "topaz20", "port": "emulator",
                         **DEFAULT_PORT["topaz20"], "retries": 3,
                         "pumps": [{"pump": 1, "addresses": {"1": 1, "2": 2}}]},
                        {"name": "Линия 2", "protocol": "iskra", "port": "emulator",
                         **DEFAULT_PORT["iskra"], "retries": 3, "pumps": []}]
        cfg["levelgauges"] = [{"name": "Сенс 1", "type": "sens", "port": "emulator", "baudrate": 9600,
                               "bytesize": 8, "parity": "N", "stopbits": 1, "timeout": 0.5,
                               "tanks": [{"tank": 1, "probe": 1}]},
                              {"name": "Расчётный", "type": "math", "tanks": []}]
        return cfg

    def line_page(self, w, i=1):
        w.open_page(f"line:{i}")
        return w.pages["devices"].line_page

    def gauge_page(self, w, i=1):
        w.open_page(f"gauge:{i}")
        return w.pages["devices"].gauge_page

    def test_overview_lists_lines_and_gauges(self):
        w = self.make(self.lines_cfg())
        w.open_page("devices")
        page = w.pages["devices"]
        self.assertEqual(page.table.rowCount(), 4)
        self.assertEqual(page.table.item(0, 0).text(), "Линия 1")
        self.assertIn("emulator", page.table.item(0, 3).text())
        page.add_gauge_button.click()
        self.assertEqual(len(w.cfg["levelgauges"]), 3)
        page.table.selectRow(0)
        page.add_line_button.click()
        self.assertEqual(len(w.cfg["lines"]), 3)
        self.assertIn("line:2", [t.data(0, 256) for i in self.top(w) for t in [i.child(k) for k in range(i.childCount())]])
        page.table.selectRow(2)                     # «Линия 3» — последняя линия
        with mock.patch.object(Page, "ask_delete", return_value=False) as ask:
            page.delete_button.click()
        self.assertIn("Линия 3", ask.call_args.args[0])
        self.assertEqual(len(w.cfg["lines"]), 3)    # отказ — ничего не удалено
        with mock.patch.object(Page, "ask_delete", return_value=True):
            page.delete_button.click()
        self.assertEqual(len(w.cfg["lines"]), 2)
        page.table.selectRow(2)                     # теперь первый уровнемер
        with mock.patch.object(Page, "ask_delete", return_value=True) as ask:
            page.delete_button.click()
        self.assertIn("Сенс 1", ask.call_args.args[0])
        self.assertEqual(len(w.cfg["levelgauges"]), 2)

    def test_pump_on_other_line_is_grey(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 1)
        box1, box2 = page.pump_boxes[1], page.pump_boxes[2]
        self.assertFalse(box1.isEnabled())
        self.assertIn("(на Линия 1)", box1.text())
        self.assertTrue(box2.isEnabled())
        box2.setChecked(True)
        self.assertEqual(w.cfg["lines"][1]["pumps"], [{"pump": 2, "addresses": {"1": 1, "2": 2}}])
        box2.setChecked(False)
        self.assertEqual(w.cfg["lines"][1]["pumps"], [])

    def test_auto_addresses(self):
        cfg = self.lines_cfg()
        for p in cfg["pumps"][:2]:
            p["nozzles"] = [{"number": 1, "tank": 1}, {"number": 2, "tank": 1}]
        cfg["lines"][0]["pumps"] = [{"pump": 2, "addresses": {"1": 9, "2": 8}},
                                    {"pump": 1, "addresses": {"1": 7, "2": 6}}]
        w = self.make(cfg)
        page = self.line_page(w, 0)
        page.auto_button.click()
        got = {lp["pump"]: lp["addresses"] for lp in w.cfg["lines"][0]["pumps"]}
        self.assertEqual(got, {1: {"1": 1, "2": 2}, 2: {"1": 3, "2": 4}})
        self.assertEqual([page.table.item(r, page.C_ADDR).text() for r in range(4)], ["1", "2", "3", "4"])

    def test_address_edit_rejects_duplicate(self):
        cfg = self.lines_cfg()
        cfg["pumps"][0]["nozzles"] = [{"number": 1, "tank": 1}, {"number": 2, "tank": 1}]
        w = self.make(cfg)
        page = self.line_page(w, 0)
        page.table.item(1, page.C_ADDR).setText("1")
        self.assertEqual(w.cfg["lines"][0]["pumps"][0]["addresses"]["2"], 2)
        self.assertFalse(w.pages["devices"].error_label.isHidden())
        self.assertEqual(page.table.item(1, page.C_ADDR).text(), "2")
        page.table.item(1, page.C_ADDR).setText("5")
        self.assertEqual(w.cfg["lines"][0]["pumps"][0]["addresses"]["2"], 5)

    def test_protocol_switch_defaults(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 0)
        page.protocol.setCurrentIndex(page.protocol.findData("iskra"))
        line = w.cfg["lines"][0]
        self.assertEqual((line["baudrate"], line["bytesize"], line["parity"], line["stopbits"]), (9600, 8, "N", 1))
        self.assertEqual(line["protocol"], "iskra")
        self.assertEqual(line["timeout"], 0.5)

    def test_line_fields_write_to_cfg(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 1)
        page.name.setText("Новая")
        page.port.setEditText("COM7")
        page.retries.setValue(5)
        page.timeout.setValue(700)
        line = w.cfg["lines"][1]
        self.assertEqual((line["name"], line["port"], line["retries"], line["timeout"]), ("Новая", "COM7", 5, 0.7))
        self.assertIn("Новая", [i.child(k).text(0) for i in self.top(w) for k in range(i.childCount())])

    def test_protocol_params_dialog_keys(self):
        line = {"protocol": "topaz20"}
        dlg = ProtocolDialog(None, line)
        dlg.price_fmt.setCurrentIndex(dlg.price_fmt.findData(1))
        dlg.direct_start.setChecked(False)
        dlg.apply()
        self.assertEqual((line["currency_decimals"], line["direct_start"]), (1, False))
        self.assertEqual(line["topup_mode"], "before_confirm")
        dlg.topup_mode.setCurrentIndex(dlg.topup_mode.findData("confirm_first"))
        dlg.apply()
        self.assertEqual(line["topup_mode"], "confirm_first")
        self.assertNotIn("iskra_volume_mode", line)
        line = {"protocol": "iskra"}
        dlg = ProtocolDialog(None, line)
        dlg.vol_mode.setCurrentIndex(dlg.vol_mode.findData("remaining"))
        dlg.apply()
        self.assertEqual(line["iskra_volume_mode"], "remaining")
        self.assertNotIn("currency_decimals", line)

    def test_protocol_params_dialog_pde(self):
        line = {"name": "P", "protocol": "pde", "currency_decimals": 1, "pde_extended": True,
                "pde_money_round": "up", "pde_fuel_codes": {"11": 2, "12": 1}}
        dlg = ProtocolDialog(None, line)
        self.assertEqual((dlg.pde_price.currentData(), dlg.pde_ext.isChecked(), dlg.pde_round.currentData(),
                          dlg.pde_codes.text()), (1, True, "up", "11=2, 12=1"))
        self.assertIn("рукав = номер пистолета", dlg.pde_hint.text())
        self.assertTrue(all(w.isEnabled() for w in (dlg.pde_price, dlg.pde_ext, dlg.pde_round, dlg.pde_codes)))
        self.assertFalse(dlg.price_fmt.isEnabled() or dlg.direct_start.isEnabled() or dlg.vol_mode.isEnabled())
        dlg.pde_price.setCurrentIndex(dlg.pde_price.findData(2))
        dlg.pde_ext.setChecked(False)
        dlg.pde_round.setCurrentIndex(dlg.pde_round.findData("half"))
        dlg.pde_codes.setText("21=3; 22=4")
        dlg.apply()
        self.assertEqual((line["currency_decimals"], line["pde_extended"], line["pde_money_round"],
                          line["pde_fuel_codes"]), (2, False, "half", {"21": 3, "22": 4}))
        self.assertNotIn("direct_start", line)
        self.assertNotIn("iskra_volume_mode", line)
        dlg = ProtocolDialog(None, {"protocol": "topaz20"})     # чужие поля PDE серые
        self.assertFalse(any(w.isEnabled() for w in (dlg.pde_price, dlg.pde_ext, dlg.pde_round, dlg.pde_codes)))

    def test_protocol_params_dialog_pde_bad_codes_stay_open(self):
        line = {"name": "P", "protocol": "pde", "pde_fuel_codes": {"11": 2}}
        dlg = ProtocolDialog(None, line)
        dlg.pde_codes.setText("11:2")
        dlg.accept()
        self.assertNotEqual(dlg.result(), ProtocolDialog.Accepted)
        self.assertFalse(dlg.error_label.isHidden())
        self.assertIn("11=2, 12=1", dlg.error_label.text())
        self.assertEqual(line["pde_fuel_codes"], {"11": 2})     # рабочая копия не тронута
        dlg.pde_codes.setText("")                               # пусто — код = номер рукава
        dlg.accept()
        self.assertEqual(dlg.result(), ProtocolDialog.Accepted)
        dlg.apply()
        self.assertEqual(line["pde_fuel_codes"], {})

    def test_protocol_switch_drops_other_protocol_keys(self):
        cfg = self.lines_cfg()
        cfg["lines"][0].update(protocol="pde", currency_decimals=1, pde_extended=True, pde_money_round="up",
                               pde_fuel_codes={"11": 2}, pde_full_limit="100", direct_start=False,
                               iskra_volume_mode="remaining")
        w = self.make(cfg)
        page = self.line_page(w, 0)
        page.protocol.setCurrentIndex(page.protocol.findData("topaz20"))
        line = w.cfg["lines"][0]
        self.assertEqual(line["currency_decimals"], 2)                  # 1 знак PDE ≠ формат 3.1 Топаза
        self.assertFalse([k for k in line if k.startswith("pde_")], line)
        self.assertNotIn("iskra_volume_mode", line)
        self.assertNotIn("direct_start", line)                          # «V» — заводское по умолчанию
        line.update(direct_start=False, currency_decimals=1)
        page.protocol.setCurrentIndex(page.protocol.findData("iskra"))
        self.assertEqual(line["currency_decimals"], 2)
        self.assertNotIn("direct_start", line)

    def pde_lines_cfg(self, pumps):
        cfg = self.lines_cfg()
        for p in cfg["pumps"][:3]:
            p["nozzles"] = [{"number": 1, "tank": 1}, {"number": 2, "tank": 1}]
        cfg["lines"][0].update(protocol="pde", **DEFAULT_PORT["pde"])
        cfg["lines"][0]["pumps"] = pumps
        return cfg

    def addr_column(self, page):
        t = page.table
        return [(t.item(r, page.C_PUMP).text(), t.item(r, page.C_NOZZLE).text(), t.item(r, page.C_ADDR).text())
                for r in range(t.rowCount())]

    def test_pde_one_address_per_pump(self):
        w = self.make(self.pde_lines_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 2}]))
        page = self.line_page(w, 0)
        self.assertEqual(page.table.horizontalHeaderItem(page.C_ADDR).text(), "Адрес ТРК")
        self.assertTrue(page.pde_hint.isVisibleTo(page))
        self.assertEqual(self.addr_column(page), [("1", "1", "1"), ("1", "2", "1"), ("2", "1", "2"), ("2", "2", "2")])
        page.table.item(1, page.C_ADDR).setText("3")                   # правка у пист. 2 — для всей ТРК 1
        self.assertEqual(w.cfg["lines"][0]["pumps"][0], {"pump": 1, "side": 3})
        self.assertEqual(self.addr_column(page)[:2], [("1", "1", "3"), ("1", "2", "3")])
        page.table.item(2, page.C_ADDR).setText("3")                   # адрес ТРК 1 — не дать
        self.assertEqual(w.cfg["lines"][0]["pumps"][1], {"pump": 2, "side": 2})
        self.assertEqual(page.table.item(2, page.C_ADDR).text(), "2")
        self.assertIn("Адрес ТРК 3", w.pages["devices"].error_label.text())
        self.assertEqual(check(w.cfg)[0], [])

    def test_topaz_line_keeps_nozzle_addresses(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 0)
        self.assertEqual(page.table.horizontalHeaderItem(page.C_ADDR).text(), "Адрес")
        self.assertFalse(page.pde_hint.isVisibleTo(page))

    def test_auto_addresses_pde_sides(self):
        w = self.make(self.pde_lines_cfg([{"pump": 2, "side": 5}, {"pump": 1, "side": 7}]))
        page = self.line_page(w, 0)
        page.auto_button.click()
        self.assertEqual(sorted(w.cfg["lines"][0]["pumps"], key=lambda x: x["pump"]),
                         [{"pump": 1, "side": 1}, {"pump": 2, "side": 2}])
        self.assertEqual([a for _p, _n, a in self.addr_column(page)], ["1", "1", "2", "2"])
        errors, warns = check(w.cfg)
        self.assertEqual(errors, [])
        self.assertFalse([t for t in warns if "PDE" in t])

    def test_old_pde_addresses_migrated_in_window(self):
        w = self.make(self.pde_lines_cfg([{"pump": 1, "addresses": {"1": 11, "2": 12}},
                                          {"pump": 2, "addresses": {"1": 13, "2": 14}}]))
        self.assertEqual(w.cfg["lines"][0]["pumps"], [{"pump": 1, "side": 1}, {"pump": 2}])
        self.assertTrue(any("ТРК 2" in t for t in w.migrate_warnings), w.migrate_warnings)
        self.assertTrue(any("ТРК 2 нет адреса ТРК" in e.text for e in check(w.cfg)[0]))
        page = self.line_page(w, 0)
        self.assertEqual([a for p, _n, a in self.addr_column(page) if p == "2"], ["", ""])
        page.table.item(2, page.C_ADDR).setText("2")                   # наладчик вводит адрес с колонки
        self.assertEqual(w.cfg["lines"][0]["pumps"][1], {"pump": 2, "side": 2})
        self.assertEqual(check(w.cfg)[0], [])

    def test_pde_address_limit_50(self):
        w = self.make(self.pde_lines_cfg([{"pump": 1, "side": 1}]))
        page = self.line_page(w, 0)
        page.table.item(0, page.C_ADDR).setText("51")
        self.assertEqual(w.cfg["lines"][0]["pumps"][0], {"pump": 1, "side": 1})
        self.assertIn("50", w.pages["devices"].error_label.text())
        page.table.item(0, page.C_ADDR).setText("50")
        self.assertEqual(w.cfg["lines"][0]["pumps"][0], {"pump": 1, "side": 50})

    def test_p24_codes_follow_address_change(self):
        cfg = self.pde_lines_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 2}])
        cfg["lines"][0]["pde_fuel_codes"] = {"11": 3, "12": 4, "21": 5}
        w = self.make(cfg)
        page = self.line_page(w, 0)
        line = w.cfg["lines"][0]
        page.table.item(0, page.C_ADDR).setText("3")                   # ТРК 1: адрес 1 -> 3
        self.assertEqual(line["pde_fuel_codes"], {"31": 3, "32": 4, "21": 5})
        line["pumps"][0]["side"] = 2
        line["pumps"][1]["side"] = 1
        line["pde_fuel_codes"] = {"21": 3, "22": 4, "11": 5}
        page.load(w.cfg, 0)
        page.auto_button.click()                                        # 2, 1 -> 1, 2: коды меняются местами
        self.assertEqual(line["pde_fuel_codes"], {"11": 3, "12": 4, "21": 5})
        w.open_page("pumps")
        pumps = w.pages["pumps"]
        pumps.select(1)
        pumps.nozzle_table.item(1, pumps.N_NO).setText("5")             # пист. 2 ТРК 1 -> 5
        self.assertEqual(line["pde_fuel_codes"], {"11": 3, "15": 4, "21": 5})
        self.assertFalse([t for t in check(w.cfg)[1] if "P24" in t])


    def test_add_pump_to_pde_line_gets_next_side(self):
        w = self.make(self.pde_lines_cfg([{"pump": 1, "side": 1}]))
        page = self.line_page(w, 0)
        page.pump_boxes[2].setChecked(True)
        self.assertEqual(w.cfg["lines"][0]["pumps"][1], {"pump": 2, "side": 2})
        w.cfg["lines"][0]["pumps"][0]["side"] = 3                       # сторона 1 освободилась
        page.load(w.cfg, 0)
        page.pump_boxes[3].setChecked(True)
        self.assertEqual(w.cfg["lines"][0]["pumps"][2], {"pump": 3, "side": 1})

    def test_protocol_switch_converts_addresses(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 0)
        page.protocol.setCurrentIndex(page.protocol.findData("pde"))
        self.assertEqual(w.cfg["lines"][0]["pumps"], [{"pump": 1, "side": 1}])
        self.assertEqual(page.table.horizontalHeaderItem(page.C_ADDR).text(), "Адрес ТРК")
        page.protocol.setCurrentIndex(page.protocol.findData("topaz20"))
        self.assertEqual(w.cfg["lines"][0]["pumps"], [{"pump": 1, "addresses": {"1": 1, "2": 2}}])

    def test_add_nozzle_on_pde_line_needs_no_address(self):
        w = self.make(self.pde_lines_cfg([{"pump": 1, "side": 1}]))
        w.open_page("pumps")
        pumps = w.pages["pumps"]
        pumps.select(1)
        pumps.add_nozzle_button.click()
        self.assertEqual(w.cfg["lines"][0]["pumps"], [{"pump": 1, "side": 1}])
        page = self.line_page(w, 0)
        self.assertEqual(self.addr_column(page)[2], ("1", "3", "1"))

    def test_protocol_switch_to_pde_defaults(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 0)
        page.protocol.setCurrentIndex(page.protocol.findData("pde"))
        line = w.cfg["lines"][0]
        self.assertEqual(line["protocol"], "pde")
        self.assertEqual((line["baudrate"], line["bytesize"], line["parity"], line["stopbits"], line["timeout"]),
                         (9600, 7, "E", 2, 0.15))
        self.assertEqual(page.timeout.value(), 150)
        w.open_page("devices")
        self.assertEqual(w.pages["devices"].table.item(0, 2).text(), "PDE (Tatsuno)")

    def test_tank_on_other_gauge_is_grey(self):
        w = self.make(self.lines_cfg())
        page = self.gauge_page(w, 1)
        self.assertFalse(page.tank_boxes[1].isEnabled())
        self.assertIn("(на Сенс 1)", page.tank_boxes[1].text())
        page.tank_boxes[2].setChecked(True)
        self.assertEqual(w.cfg["levelgauges"][1]["tanks"], [{"tank": 2, "probe": 1}])
        page.probe_spins[2].setValue(4)
        self.assertEqual(w.cfg["levelgauges"][1]["tanks"], [{"tank": 2, "probe": 4}])

    def test_gauge_unknown_tank_can_be_unticked(self):
        cfg = self.lines_cfg()
        cfg["levelgauges"][1]["tanks"] = [{"tank": 99, "probe": 3}]
        w = self.make(cfg)
        self.assertTrue(any(p.page == "gauge:1" for p in check(w.cfg)[0]))       # файл уже сломан
        page = self.gauge_page(w, 1)
        self.assertTrue(page.tank_boxes[99].isChecked())
        self.assertIn("99", page.tank_boxes[99].text())
        page.tank_boxes[99].setChecked(False)
        self.assertEqual(w.cfg["levelgauges"][1]["tanks"], [])
        self.assertEqual([p for p in check(w.cfg)[0] if p.page == "gauge:1"], [])

    def test_math_gauge_hides_port(self):
        w = self.make(self.lines_cfg())
        page = self.gauge_page(w, 1)
        self.assertTrue(page.port_group.isHidden())
        page.type_box.setCurrentIndex(page.type_box.findData("struna"))
        self.assertFalse(page.port_group.isHidden())
        self.assertEqual(w.cfg["levelgauges"][1]["type"], "struna")
        self.assertIn("port", w.cfg["levelgauges"][1])
        page.type_box.setCurrentIndex(page.type_box.findData("math"))
        self.assertTrue(page.port_group.isHidden())

    def test_pump_renumber_in_pumps_page_refreshes_line_page(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 0)
        w.open_page("pumps")
        w.pages["pumps"].pump_table.item(0, 0).setText("9")
        w.open_page("line:0")
        self.assertIn(9, page.pump_boxes)

    def tree_texts(self, w):
        return [i.child(k).text(0) for i in self.top(w) for k in range(i.childCount())]

    def test_typing_name_not_disturbed(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 0)
        page.name.clear()
        type_text(page.name, "Линия Север")
        self.assertEqual(page.name.text(), "Линия Север")
        self.assertEqual(w.cfg["lines"][0]["name"], "Линия Север")
        self.assertIn("Линия Север", self.tree_texts(w))
        page.name.setText("Хвост  ")                   # пробелы в конце не ломают ввод, в рабочей копии — после editingFinished
        self.assertEqual(page.name.text(), "Хвост  ")
        page.name.editingFinished.emit()
        self.assertEqual(w.cfg["lines"][0]["name"], "Хвост")
        self.assertEqual(page.name.text(), "Хвост  ")

    def test_typing_port_not_disturbed(self):
        w = self.make(self.lines_cfg())
        page = self.line_page(w, 0)
        page.port.lineEdit().clear()
        type_text(page.port.lineEdit(), "tcp://10.0.0.5:4001")
        self.assertEqual(page.port.currentText(), "tcp://10.0.0.5:4001")
        self.assertEqual(w.cfg["lines"][0]["port"], "tcp://10.0.0.5:4001")
        type_text(page.port.lineEdit(), " ")
        self.assertEqual(page.port.currentText(), "tcp://10.0.0.5:4001 ")        # пробел в конце не съеден
        page.port.lineEdit().editingFinished.emit()
        self.assertEqual(w.cfg["lines"][0]["port"], "tcp://10.0.0.5:4001")

    def test_typing_gauge_name_not_disturbed(self):
        w = self.make(self.lines_cfg())
        page = self.gauge_page(w, 0)
        page.name.clear()
        type_text(page.name, "Сенс Юг")
        self.assertEqual(page.name.text(), "Сенс Юг")
        self.assertEqual(w.cfg["levelgauges"][0]["name"], "Сенс Юг")
        self.assertIn("Сенс Юг", self.tree_texts(w))

    def test_probe_unique_on_gauge(self):
        w = self.make(self.lines_cfg())
        page = self.gauge_page(w, 0)                # на уровнемере резервуар 1, зонд 1
        page.tank_boxes[2].setChecked(True)
        self.assertEqual(w.cfg["levelgauges"][0]["tanks"], [{"tank": 1, "probe": 1}, {"tank": 2, "probe": 2}])
        page.probe_spins[2].setValue(1)             # занят резервуаром 1
        self.assertEqual(page.probe_spins[2].value(), 2)
        self.assertEqual(w.cfg["levelgauges"][0]["tanks"][1]["probe"], 2)
        self.assertFalse(w.pages["devices"].error_label.isHidden())
        page.probe_spins[2].setValue(7)
        self.assertEqual(w.cfg["levelgauges"][0]["tanks"][1]["probe"], 7)


if __name__ == "__main__":
    unittest.main()
