"""Настройки кассы: перевод оснований, проверки, страница «Касса», кассир, флажки чека у основания."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from azsfront.bases import ws_settings  # noqa: E402
from azsfront.kassa.base import DRIVER_NAMES, make_kassa  # noqa: E402
from azsfront.kassa.poscenter import DEFAULTS as POSCENTER_DEFAULTS, PoscenterKassa  # noqa: E402
from azsfront.stationcfg import check, migrate  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from test_stationcfg import new_cfg  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

ENTITY = {"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}


def kassa_cfg() -> dict:
    cfg = new_cfg()
    cfg["legal_entities"] = [dict(ENTITY)]
    cfg["kassa"] = {"driver": "emul", "legal_entity": 1}
    cfg.setdefault("workstation", {})["cashier"] = "Иванов И. И."
    return cfg


def problems(cfg) -> list[tuple]:
    return [(p.page, p.text, p.field) for p in check(cfg)[0]]


class MigrateTest(unittest.TestCase):
    def test_migrate_payment_fields(self):
        cfg = new_cfg()
        for name, p in cfg["payments"].items():
            with self.subTest(name):
                self.assertEqual(p["receipt"], not p.get("tech"))
                self.assertFalse(p["allow_no_receipt"])
                self.assertEqual(p["receipt_mode"], "fact")

    def test_migrate_new_format_adds_fields_once(self):
        cfg = new_cfg()
        for p in cfg["payments"].values():
            for k in ("receipt", "allow_no_receipt", "receipt_mode"):
                p.pop(k)
        first = next(iter(cfg["payments"].values()))
        first["allow_no_receipt"] = True
        out, warns = migrate(cfg)
        self.assertTrue(next(iter(out["payments"].values()))["allow_no_receipt"])     # не перезаписано
        self.assertTrue(all("receipt" in p for p in out["payments"].values()))
        self.assertEqual(migrate(out)[0], out)

    def test_ws_cashier_defaults(self):
        ws = ws_settings({})
        self.assertEqual((ws["cashier"], ws["cashier_inn"]), ("", ""))


class CheckTest(unittest.TestCase):
    def test_no_kassa_section_ok(self):
        self.assertEqual(problems(new_cfg()), [])

    def test_kassa_ok(self):
        self.assertEqual(problems(kassa_cfg()), [])

    def test_check_kassa(self):
        cases = []
        cfg = kassa_cfg()
        cfg["kassa"]["legal_entity"] = None
        cases.append((cfg, ("cashbox", "Выберите юрлицо кассы", "legal_entity")))
        cfg = kassa_cfg()
        cfg["kassa"]["legal_entity"] = 5
        cases.append((cfg, ("cashbox", "Нет юрлица с кодом 5", "legal_entity")))
        cfg = kassa_cfg()
        name = next(iter(cfg["payments"]))
        cfg["payments"][name]["receipt_mode"] = "advance"
        cases.append((cfg, (f"payment:{name}", "режим «аванс» будет в следующем шаге кассы", "receipt_mode")))
        for cfg, want in cases:
            with self.subTest(want[1]):
                self.assertIn(want, problems(cfg))

    def test_cashier_not_needed(self):
        cfg = kassa_cfg()
        cfg["workstation"]["cashier"] = ""
        cfg["workstation"]["cashier_inn"] = "12345"
        self.assertEqual(problems(cfg), [])

    def test_cashier_not_needed_without_kassa(self):
        cfg = new_cfg()
        cfg.setdefault("workstation", {})["cashier"] = ""
        self.assertEqual(problems(cfg), [])


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.wins = []

    def tearDown(self):
        for w in self.wins:
            w.close()
            w.deleteLater()
        self.tmp.cleanup()

    def make(self, cfg):
        w = SettingsWindow(None, cfg, self.path)
        self.wins.append(w)
        return w

    def test_kassa_page_writes_cfg(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [dict(ENTITY)]
        w = self.make(cfg)
        w.open_page("cashbox")
        page = w.stack.currentWidget()
        self.assertEqual(page.page_id, "cashbox")
        page.driver.setCurrentIndex(page.driver.findData("emul"))
        page.entity.setCurrentIndex(page.entity.findData(1))
        k = w.cfg["kassa"]
        self.assertEqual((k["driver"], k["legal_entity"]), ("emul", 1))
        self.assertEqual(k["emul"], {"receipts_file": "data/kassa_emul.txt", "state_file": "data/kassa_emul.json",
                                     "commands_file": "data/kassa_emul_cmd.txt"})
        page.receipts_file.setText("data/x.txt")
        page.receipts_file.editingFinished.emit()
        self.assertEqual(w.cfg["kassa"]["emul"]["receipts_file"], "data/x.txt")
        dev = next(w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())
                   if w.tree.topLevelItem(i).data(0, 256) == "devices")
        cash = dev.child(dev.childCount() - 1)
        self.assertEqual(cash.data(0, 256), "cashbox")
        self.assertTrue(cash.flags() & cash.flags().ItemIsEnabled)

    def test_free_receipt_field(self):
        w = self.make(new_cfg())
        w.open_page("control")
        page = w.stack.currentWidget()
        self.assertFalse(hasattr(page, "cashier"))
        page.free_receipt.setChecked(True)
        self.assertIs(w.cfg["workstation"]["free_receipt"], True)

    def test_payment_receipt_flags_hidden_for_tech(self):
        cfg = new_cfg()
        w = self.make(cfg)
        cash = next(n for n, p in cfg["payments"].items() if not p.get("tech"))
        tech = next(n for n, p in cfg["payments"].items() if p.get("tech"))
        w.open_page(f"payment:{cash}")
        card = w.stack.currentWidget().card
        self.assertFalse(card.receipt.isHidden())
        card.allow_no_receipt.setChecked(True)
        card.receipt.setChecked(False)
        p = w.cfg["payments"][cash]
        self.assertEqual((p["receipt"], p["allow_no_receipt"]), (False, True))
        w.open_page(f"payment:{tech}")
        card = w.stack.currentWidget().card
        self.assertTrue(card.receipt.isHidden())
        self.assertTrue(card.allow_no_receipt.isHidden())

    def test_postpay_checkbox_saved(self):
        cfg = new_cfg()
        w = self.make(cfg)
        cash = next(n for n, p in cfg["payments"].items() if not p.get("tech"))
        tech = next(n for n, p in cfg["payments"].items() if p.get("tech"))
        w.open_page(f"payment:{cash}")
        card = w.stack.currentWidget().card
        self.assertFalse(card.postpay.isChecked())
        self.assertTrue(card.postpay.isEnabled())
        card.postpay.setChecked(True)
        self.assertIs(w.cfg["payments"][cash]["postpay"], True)
        w.open_page(f"payment:{tech}")
        self.assertFalse(w.stack.currentWidget().card.postpay.isEnabled())
        w.open_page(f"payment:{cash}")
        card = w.stack.currentWidget().card
        card.tech.setChecked(True)                      # техотпуск переходит к этому основанию
        self.assertFalse(card.postpay.isEnabled())
        self.assertFalse(card.postpay.isChecked())
        self.assertIs(w.cfg["payments"][cash]["postpay"], False)


def poscenter_cfg(**params) -> dict:
    cfg = kassa_cfg()
    cfg["kassa"] = {"driver": "poscenter", "legal_entity": 1, "poscenter": {**POSCENTER_DEFAULTS, **params}}
    return cfg


class PoscenterSettingsTest(unittest.TestCase):
    def test_make_kassa_poscenter(self):
        k = make_kassa({"driver": "poscenter", "poscenter": {"com_port": 7}})
        self.assertIsInstance(k, PoscenterKassa)
        self.assertEqual(k.p["com_port"], 7)
        self.assertFalse(k.bridge.alive)                     # посредник не стартует до open()

    def test_driver_name(self):
        self.assertEqual(DRIVER_NAMES["poscenter"], "Посцентр (Штрих, Ритейл)")

    def test_check_poscenter_ok(self):
        self.assertEqual(problems(poscenter_cfg()), [])
        self.assertEqual(problems(poscenter_cfg(connection="tcp", ip="192.168.137.111")), [])

    def test_check_poscenter(self):
        cases = [
            ({"com_port": 0}, "COM-порт — от 1 до 255", "com_port"),
            ({"com_port": 256}, "COM-порт — от 1 до 255", "com_port"),
            ({"connection": "tcp", "ip": ""}, "Укажите IP-адрес кассы", "ip"),
            ({"connection": "tcp", "ip": "1.2.3.4", "tcp_port": 0}, "TCP-порт — от 1 до 65535", "tcp_port"),
            ({"password": "abc"}, "Пароль кассы — число до 8 цифр", "password"),
            ({"password": 123456789}, "Пароль кассы — число до 8 цифр", "password"),
            ({"cashless_summ": 1}, "Тип оплаты для безнала — от 2 до 13", "cashless_summ"),
            ({"cashless_summ": 14}, "Тип оплаты для безнала — от 2 до 13", "cashless_summ"),
            ({"baudrate": 1234}, "Скорость 1234 не поддерживается кассой", "baudrate"),
            ({"connection": "usb"}, "Подключение кассы — COM или TCP", "connection"),
        ]
        for params, text, field in cases:
            with self.subTest(params=params):
                self.assertIn(("cashbox", text, field), problems(poscenter_cfg(**params)))


class PoscenterPageTest(WindowTest):
    def page(self, cfg):
        w = self.make(cfg)
        w.open_page("cashbox")
        return w, w.stack.currentWidget()

    def test_poscenter_defaults_on_select(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [dict(ENTITY)]
        w, page = self.page(cfg)
        page.driver.setCurrentIndex(page.driver.findData("poscenter"))
        self.assertEqual(w.cfg["kassa"]["poscenter"], POSCENTER_DEFAULTS)
        page.com_port.setValue(7)
        page.baudrate.setCurrentIndex(page.baudrate.findData(57600))
        page.connection.setCurrentIndex(page.connection.findData("tcp"))
        page.ip.setText("192.168.137.111")
        page.ip.editingFinished.emit()
        page.password.setText("1")
        page.password.editingFinished.emit()
        page.cashless_summ.setValue(4)
        pc = w.cfg["kassa"]["poscenter"]
        self.assertEqual((pc["com_port"], pc["baudrate"], pc["connection"], pc["ip"], pc["password"],
                          pc["cashless_summ"]), (7, 57600, "tcp", "192.168.137.111", 1, 4))

    def test_poscenter_fields_visible_only_for_driver(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [dict(ENTITY)]
        w, page = self.page(cfg)
        page.driver.setCurrentIndex(page.driver.findData("emul"))
        self.assertTrue(page.poscenter_box.isHidden())
        self.assertFalse(page.receipts_file.isHidden())
        page.driver.setCurrentIndex(page.driver.findData("poscenter"))
        self.assertFalse(page.poscenter_box.isHidden())
        self.assertTrue(page.receipts_file.isHidden())

    def test_loads_saved_values(self):
        w, page = self.page(poscenter_cfg(com_port=9, baudrate=9600, cashless_summ=3))
        self.assertEqual((page.com_port.value(), page.baudrate.currentData(), page.cashless_summ.value()),
                         (9, 9600, 3))

if __name__ == "__main__":
    unittest.main()


def atol_cfg(**params) -> dict:
    from azsfront.kassa.atol import DEFAULTS as ATOL_DEFAULTS
    cfg = kassa_cfg()
    cfg["kassa"] = {"driver": "atol", "legal_entity": 1, "atol": {**ATOL_DEFAULTS, **params}}
    return cfg


class AtolSettingsTest(unittest.TestCase):
    def test_check_atol_ok(self):
        self.assertEqual(problems(atol_cfg()), [])
        self.assertEqual(problems(atol_cfg(connection="tcp", ip="192.168.1.5")), [])
        self.assertEqual(problems(atol_cfg(connection="usb")), [])

    def test_check_atol(self):
        cases = [
            ({"com_port": 0}, "COM-порт — от 1 до 255", "com_port"),
            ({"connection": "tcp", "ip": ""}, "Укажите IP-адрес кассы", "ip"),
            ({"connection": "tcp", "ip": "1.2.3.4", "tcp_port": 0}, "TCP-порт — от 1 до 65535", "tcp_port"),
            ({"connection": "serial"}, "Подключение кассы — COM, TCP или USB", "connection"),
            ({"model": "abc"}, "Модель кассы — число (500 — определить автоматически)", "model"),
            ({"tax_types": {}}, "Ставки НДС по налоговым группам заданы неверно", "tax_types"),
        ]
        for params, text, field in cases:
            with self.subTest(params=params):
                self.assertIn(("cashbox", text, field), problems(atol_cfg(**params)))


class AtolPageTest(PoscenterPageTest):
    def test_atol_defaults_on_select(self):
        from azsfront.kassa.atol import DEFAULTS as ATOL_DEFAULTS
        cfg = new_cfg()
        cfg["legal_entities"] = [dict(ENTITY)]
        w, page = self.page(cfg)
        page.driver.setCurrentIndex(page.driver.findData("atol"))
        self.assertEqual(w.cfg["kassa"]["atol"], ATOL_DEFAULTS)
        self.assertFalse(page.atol_box.isHidden())
        self.assertTrue(page.poscenter_box.isHidden())
        page.a_com_port.setValue(5)
        page.a_connection.setCurrentIndex(page.a_connection.findData("tcp"))
        page.a_ip.setText("192.168.1.5")
        page.a_ip.editingFinished.emit()
        a = w.cfg["kassa"]["atol"]
        self.assertEqual((a["com_port"], a["connection"], a["ip"]), (5, "tcp", "192.168.1.5"))
        self.assertEqual(a["tax_types"], ATOL_DEFAULTS["tax_types"])         # ставки НДС при правке не теряются


class AddKassaTest(WindowTest):
    """Касса добавляется на странице «Устройства» (список драйверов), как линия или уровнемер."""

    def devices(self, cfg):
        w = self.make(cfg)
        w.open_page("devices")
        return w, w.pages["devices"]

    def pick(self, monkey_name):
        from unittest import mock
        return mock.patch("azsfront.ui.settings.pages_devices.QInputDialog.getItem", return_value=(monkey_name, True))

    def test_add_kassa_with_driver_list(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [dict(ENTITY)]
        cfg.pop("kassa", None)
        w, page = self.devices(cfg)
        self.assertTrue(page.add_kassa_button.isEnabled())
        with self.pick("АТОЛ 10"):
            page.add_kassa_button.click()
        k = w.cfg["kassa"]
        self.assertEqual((k["driver"], k["legal_entity"]), ("atol", ENTITY["code"]))
        self.assertIn("atol", k)
        self.assertFalse(page.add_kassa_button.isEnabled())
        self.assertEqual(page.table.item(page.table.rowCount() - 1, 2).text(), "АТОЛ 10")
        ids = [w.tree.topLevelItem(i).child(k).data(0, 256) for i in range(w.tree.topLevelItemCount())
               for k in range(w.tree.topLevelItem(i).childCount())]
        self.assertIn("cashbox", ids)

    def test_cancel_adds_nothing(self):
        cfg = new_cfg()
        cfg.pop("kassa", None)
        w, page = self.devices(cfg)
        from unittest import mock
        with mock.patch("azsfront.ui.settings.pages_devices.QInputDialog.getItem", return_value=("", False)):
            page.add_kassa_button.click()
        self.assertFalse((w.cfg.get("kassa") or {}).get("driver"))

    def test_delete_kassa_row(self):
        from unittest import mock
        cfg = new_cfg()
        cfg["legal_entities"] = [dict(ENTITY)]
        cfg["kassa"] = {"driver": "poscenter", "legal_entity": 1, "poscenter": {"com_port": 7}}
        w, page = self.devices(cfg)
        page.table.selectRow(page.table.rowCount() - 1)
        with mock.patch.object(page, "ask_delete", return_value=True):
            page.delete_button.click()
        self.assertEqual(w.cfg["kassa"]["driver"], "")
        self.assertEqual(w.cfg["kassa"]["poscenter"], {"com_port": 7})      # параметры не теряются
        self.assertTrue(page.add_kassa_button.isEnabled())
