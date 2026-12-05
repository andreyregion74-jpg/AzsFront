"""Скидки на рабочем месте: корзина, «Последняя продажа», сквозной заказ через окно заказа (offscreen)."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.discounts.calc import quote  # noqa: E402
from azsfront.discounts.model import Discount, Step  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.ui.basket import Basket, OrderLine  # noqa: E402
from azsfront.ui.postpanel import PostPanel  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

D = Decimal
D1 = Discount(1, "Зелёные 80 к", True, (Step("*", D("0"), "rub", D("0.80")),))
D2 = Discount(2, "От 20 л", True, (Step("*", D("20"), "rub", D("1.00")),))
BASE = D("56.00")

_journals: list = []


def _journal(path: str = ":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()


def rows(b: Basket, n: int) -> list[tuple]:
    return [tuple(b.table.item(r, c).text() for c in range(4)) for r in range(n)]


class BasketTests(unittest.TestCase):
    def test_money_order_with_discount(self):
        b = Basket()
        p = quote([D1, D2], "АИ-92", BASE, PresetKind.MONEY, D(1000))
        b.show_order(1, "банковская карта", OrderLine("АИ-92", D("55.20"), PresetKind.MONEY, D(1000), p))
        self.assertEqual(rows(b, 2), [("АИ-92 (ТРК 1)", "56,00", "18,12", "1 014,72"),
                                      ("Скидка (Зелёные 80 к)", "", "", "−14,72")])
        self.assertEqual(b.total.text(), "Итого: 1 000,00 ₽")

    def test_volume_order_with_discount(self):
        b = Basket()
        p = quote([D1, D2], "АИ-92", BASE, PresetKind.VOLUME, D(25))
        b.show_order(1, "банковская карта", OrderLine("АИ-92", p.price, PresetKind.VOLUME, D(25), p))
        r = rows(b, 2)
        self.assertEqual(r[0], ("АИ-92 (ТРК 1)", "56,00", "25,00", "1 400,00"))
        self.assertEqual(r[1], ("Скидка (Зелёные 80 к, От 20 л)", "", "", "−45,00"))
        self.assertEqual(b.total.text(), "Итого: 1 355,00 ₽")

    def test_full_tank_with_discount(self):
        b = Basket()
        p = quote([D1, D2], "АИ-92", BASE, PresetKind.FULL, D(0))
        b.show_order(1, "банковская карта", OrderLine("АИ-92", p.price, PresetKind.FULL, D(0), p))
        self.assertEqual(rows(b, 2), [("АИ-92 (ТРК 1)", "56,00", "полный", "—"),
                                      ("Скидка (Зелёные 80 к)", "", "", "−0,80 ₽/л")])
        self.assertEqual(b.total.text(), "Итого: —")

    def test_without_pricing_unchanged(self):
        b = Basket()
        b.show_order(1, "наличные", OrderLine("АИ-92", BASE, PresetKind.VOLUME, D(25)))
        self.assertEqual(rows(b, 2), [("АИ-92 (ТРК 1)", "56,00", "25,00", "1 400,00"), ("", "", "", "")])
        self.assertEqual(b.total.text(), "Итого: 1 400,00 ₽")


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def recent(self, limit=200):
        return self.rows


class LastSaleTests(unittest.TestCase):
    def last(self, discount: str) -> str:
        st = Station(default_config(), _journal())
        panel = PostPanel(st, st.journal)
        panel.journal = _Rows([{"pump": 1, "fuel": "АИ-92", "volume": "25", "amount": "1355.00",
                                "finished": "2026-10-29T10:15:00", "discount": discount}])
        panel.pump = 1
        panel.refresh_last()
        return panel.last.text()

    def test_shows_discount(self):
        self.assertIn("Скидка −45,00 ₽", self.last("45.00"))

    def test_no_discount_word_without_discount(self):
        self.assertNotIn("Скидка", self.last(""))
        self.assertNotIn("Скидка", self.last("0.00"))


def config() -> dict:
    """Демо-конфиг рабочего места (три поста АИ-92 56,00) со скидками 1 и 2 у «банковская карта»."""
    cfg = default_config()
    cfg["lines"] = [{
        "name": "Линия 1", "protocol": "topaz20", "port": "emulator", "baudrate": 4800, "bytesize": 7,
        "parity": "E", "stopbits": 2, "currency_decimals": 2, "emulator_flow": "1.5",
        "nozzles": [{"addr": p, "pump": p, "number": 1, "fuel": "АИ-92", "price": "56.00"} for p in (1, 2, 3)],
    }]
    cfg["discounts"] = [
        {"code": 1, "name": "Зелёные 80 к", "enabled": True,
         "steps": [{"fuel": "*", "from": "0", "kind": "rub", "value": "0.80"}]},
        {"code": 2, "name": "От 20 л", "enabled": True,
         "steps": [{"fuel": "*", "from": "20", "kind": "rub", "value": "1.00"}]},
    ]
    cfg["payments"]["банковская карта"]["discounts"] = [1, 2]
    return cfg


class WorkstationOrderTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtCore import Qt
        self.Qt = Qt
        cfg = config()
        self.st = Station(cfg, _journal())
        self.w = Workstation(self.st, cfg, self.st.journal)
        self.w.resize(1280, 1024)
        self.w.show()
        app.processEvents()
        self.st.poll_once()

    def tearDown(self):
        close_ws(self.w)

    def keys(self, *seq):
        from PySide6.QtTest import QTest
        for k in seq:
            for ch in (k if isinstance(k, str) else [k]):
                QTest.keyClick(self.w.basis_dialog or self.w.order_dialog or self.w, ch)
        self.w.wait_idle()

    def test_card_order_gets_discount(self):
        Qt = self.Qt
        self.keys("3", "/", Qt.Key_Down, Qt.Key_Return, "25")
        d = self.w.order_dialog
        self.assertEqual(d.draft.basis.name, "банковская карта")
        self.assertTrue(d.discount_label.isVisibleTo(d))
        self.assertEqual(d.discount_label.text(), "Скидка: Зелёные 80 к, От 20 л — 54,20 ₽/л вместо 56,00")
        self.assertEqual(d.sum_label.text(), "25 л = 1 355,00 ₽")
        self.keys(Qt.Key_Return)
        o = self.st.find(3, 1).order
        self.assertIsNotNone(o.pricing)
        self.assertEqual(o.price, D("54.20"))
        self.assertEqual(o.payment, "банковская карта")
        self.assertEqual(self.w.selected, 3)
        self.w.refresh()
        self.assertEqual(self.w.basket.total.text(), "Итого: 1 355,00 ₽")

    def test_cash_order_without_discount(self):
        Qt = self.Qt
        self.keys("3", "/", Qt.Key_Return, "25")
        d = self.w.order_dialog
        self.assertEqual(d.draft.basis.name, "наличные")
        self.assertFalse(d.discount_label.isVisibleTo(d))
        self.keys(Qt.Key_Return)
        o = self.st.find(3, 1).order
        self.assertIsNone(o.pricing)
        self.assertEqual(o.price, BASE)


class DemoDiscountsTests(unittest.TestCase):
    def test_demo_discounts(self):
        from azsfront import stationcfg
        from azsfront.ui.mainmenu import demo_discounts
        cfg = demo_discounts(default_config())
        d1, d2 = cfg["discounts"]
        self.assertEqual((d1["code"], d1["name"]), (1, "Зелёные 80 к"))
        self.assertEqual(d1["steps"], [{"fuel": "*", "from": "0", "kind": "rub", "value": "0.80"}])
        self.assertEqual((d2["code"], d2["name"]), (2, "От 20 л"))
        self.assertEqual(d2["steps"], [{"fuel": "*", "from": "20", "kind": "rub", "value": "1.00"}])
        self.assertEqual(cfg["payments"]["банковская карта"]["discounts"], [1, 2])
        errors, _ = stationcfg.check(stationcfg.migrate(cfg)[0])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
