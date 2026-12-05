"""Окно ввода заказа: раскладка по макету (раздел 13), экранная клавиатура, «Принято» и «Сдача» (offscreen)."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QDialog  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.bases import load_bases  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import State  # noqa: E402
from azsfront.ui.orderdialog import OrderDialog  # noqa: E402
from azsfront.ui.orderlogic import Unit  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
_journals: list = []


def config() -> dict:
    """Демо-конфигурация: ТРК 1 — две марки, ТРК 3 — одна (АИ-95)."""
    cfg = default_config()
    for line in cfg["lines"]:
        line["nozzles"] = [n for n in line["nozzles"] if not (n["pump"] == 3 and n["number"] == 2)]
    return cfg


def tearDownModule():
    while _journals:
        _journals.pop().close()


class OrderLayoutTests(unittest.TestCase):
    def setUp(self):
        cfg = config()
        j = Journal(":memory:")
        _journals.append(j)
        self.st = Station(cfg, j)
        self.w = Workstation(self.st, cfg, j)
        self.w.resize(1280, 1024)
        self.w.show()
        self.st.poll_once()
        self.bases = {b.name: b for b in load_bases(cfg)}
        self.dialogs = []

    def tearDown(self):
        for d in self.dialogs:
            d.close()
            d.deleteLater()
        close_ws(self.w)
        app.processEvents()

    def dialog(self, pump=1, basis="наличные", unit=None, full_tank=False) -> OrderDialog:
        nozzles = [n for n in self.st.nozzles if n.pump == pump]
        d = OrderDialog(self.w, nozzles, self.bases[basis], self.w.settings, unit, full_tank)
        d.open()
        app.processEvents()
        d._opened_at -= 1.0                  # защита от щелчка сразу после открытия здесь не нужна
        self.dialogs.append(d)
        return d

    def rect(self, d, wid) -> QRect:
        return QRect(wid.mapTo(d, QPoint(0, 0)), wid.size())

    def widgets(self, d) -> dict:
        ws = {"head": d.head, "nozzle_label": d.nozzle_label, "btn_rub": d.btn_rub, "btn_lit": d.btn_lit,
              "field_order": d.field_order, "sum_label": d.sum_label, "err_label": d.err_label,
              "btn_full": d.btn_full, "btn_cancel": d.btn_cancel, "btn_back": d.btn_back, "btn_ok": d.btn_ok}
        ws.update({f"fuel {k}": b for k, b in d.fuel_buttons.items()})
        ws.update({f"quick {i}": b for i, b in enumerate(d.quick_buttons) if not b.isHidden()})
        ws.update({f"key {k}": b for k, b in d.keypad.items()})
        if d.draft.cash:
            ws.update({"field_accepted": d.field_accepted, "change_label": d.change_label,
                       "btn_no_change": d.btn_no_change})
            ws.update({f"acc {i}": b for i, b in enumerate(d.accepted_buttons)})
        return ws

    def check_layout(self, d):
        d.err_label.setText("Принято меньше суммы заказа")     # ошибка тоже должна поместиться
        app.processEvents()
        self.assertLessEqual(d.width(), 1280)
        self.assertLessEqual(d.height(), 1024)
        ws = self.widgets(d)
        box = QRect(QPoint(0, 0), d.size())
        rects = {}
        for name, wid in ws.items():
            self.assertTrue(wid.isVisible(), name)
            r = self.rect(d, wid)
            self.assertTrue(box.contains(r), f"{name} выходит за окно: {r} / {box}")
            self.assertGreaterEqual(wid.width(), wid.minimumSizeHint().width(), f"{name} обрезан по ширине")
            self.assertGreaterEqual(wid.height(), wid.minimumSizeHint().height(), f"{name} обрезан по высоте")
            rects[name] = r
        names = list(rects)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                self.assertFalse(rects[a].intersects(rects[b]), f"{a} {rects[a]} налезает на {b} {rects[b]}")

    def press(self, d, *keys):
        for k in keys:
            d.keypad[k].click()

    def test_cash_two_fuels_layout_fits(self):
        d = self.dialog(pump=1)                      # две марки, пистолет не снят
        self.assertEqual(len(d.fuel_buttons), 2)
        self.check_layout(d)

    def test_card_layout_fits_and_hides_accepted(self):
        d = self.dialog(pump=1, basis="банковская карта")
        self.assertTrue(d.field_accepted.isHidden())
        self.assertTrue(d.change_label.isHidden())
        self.check_layout(d)

    def test_liters_layout_fits(self):
        d = self.dialog(pump=3, unit=Unit.LITERS)
        self.assertEqual(d.fuel_buttons, {})
        self.check_layout(d)

    def test_fuel_button_text_and_highlight(self):
        d = self.dialog(pump=1)
        names = list(d.fuel_buttons)
        price = next(n.price for n in self.st.nozzles if n.pump == 1 and n.fuel == names[0])
        self.assertEqual(d.fuel_buttons[names[0]].text(), f"{names[0]} · {str(price).replace('.', ',')}")
        d.fuel_buttons[names[1]].click()
        self.assertTrue(d.fuel_buttons[names[1]].isChecked())
        self.assertFalse(d.fuel_buttons[names[0]].isChecked())

    def test_screen_keypad_types_into_order(self):
        d = self.dialog(pump=3)
        self.press(d, "1", "0", "0", "0")
        self.assertEqual(d.field_order.text(), "1 000")
        self.press(d, "←")
        self.assertEqual(d.field_order.text(), "100")
        self.press(d, ",", "5")
        self.assertEqual(d.field_order.text(), "100,5")

    def test_tab_then_keypad_fills_accepted_and_change(self):
        d = self.dialog(pump=3)
        self.press(d, "1", "0", "0", "0")
        QTest.keyClick(d, Qt.Key_Tab)
        self.assertEqual(d.draft.active, "accepted")
        self.press(d, "5", "0", "0", "0")
        self.assertIn("5 000", d.field_accepted.text())
        self.assertEqual(d.field_order.text(), "1 000")
        self.assertIn("Сдача", d.change_label.text())
        self.assertIn("4 000,00", d.change_label.text())
        QTest.keyClick(d, Qt.Key_Tab)
        self.assertEqual(d.draft.active, "order")

    def test_keyboard_digits_go_to_framed_field(self):
        d = self.dialog(pump=3)
        QTest.keyClicks(d, "500")
        QTest.mouseClick(d.field_accepted, Qt.LeftButton)
        self.assertEqual(d.draft.active, "accepted")
        self.assertTrue(d.field_accepted.property("active"))
        self.assertFalse(d.field_order.property("active"))
        QTest.keyClicks(d, "300")
        self.assertIn("Принято меньше суммы заказа", d.change_label.text())
        QTest.mouseClick(d.field_order, Qt.LeftButton)
        self.assertTrue(d.field_order.property("active"))
        QTest.keyClicks(d, "0")
        self.assertEqual(d.field_order.text(), "5 000")

    def test_accepted_quick_buttons(self):
        d = self.dialog(pump=3)
        self.press(d, "7", "5", "0")
        self.assertEqual([b.text() for b in d.accepted_buttons], ["1 000", "2 000", "5 000"])
        d.accepted_buttons[0].click()
        self.assertIn("1 000", d.field_accepted.text())
        self.assertIn("250,00", d.change_label.text())
        d.btn_no_change.click()
        self.assertIn("750", d.field_accepted.text())
        self.assertIn("0,00", d.change_label.text())

    def test_unit_buttons_left_of_field_and_highlighted(self):
        d = self.dialog(pump=3)
        app.processEvents()
        for b in (d.btn_rub, d.btn_lit):
            self.assertLess(self.rect(d, b).right(), self.rect(d, d.field_order).left())
        self.assertEqual(d.btn_rub.text(), "₽")
        self.assertEqual(d.btn_lit.text(), "Литры")
        self.assertTrue(d.btn_rub.isChecked())
        d.btn_lit.click()
        self.assertEqual(d.draft.unit, Unit.LITERS)
        self.assertTrue(d.btn_lit.isChecked())
        self.assertFalse(d.btn_rub.isChecked())
        QTest.keyClick(d, Qt.Key_F2)
        self.assertTrue(d.btn_rub.isChecked())

    def test_header_shows_basis_and_nozzle(self):
        d = self.dialog(pump=3, basis="банковская карта")
        self.assertEqual(d.head.text(), "ТРК 3 · банковская карта")
        self.assertEqual(d.nozzle_label.text(), "пистолет не снят")
        nz = self.st.find(3, 1)
        nz.line.emulator.lift(nz.addr)
        self.st.poll_once()
        d2 = self.dialog(pump=3)
        self.assertEqual(d2.nozzle_label.text(), f"снят пистолет {nz.fuel}")

    def test_bottom_buttons(self):
        d = self.dialog(pump=3)
        self.assertEqual(d.btn_cancel.text(), "Отмена · Esc")
        self.assertEqual(d.btn_back.text(), "← Основание")
        self.assertEqual(d.btn_ok.text(), "Оформить · Enter")

    def test_ok_button_equals_enter(self):
        d = self.dialog(pump=3, basis="банковская карта")
        d.btn_ok.click()
        self.assertEqual(d.err_label.text(), "Введите сумму")
        self.assertTrue(d.isVisible())
        self.press(d, "5", "0", "0")
        d.btn_ok.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        e = self.dialog(pump=3, basis="банковская карта")
        QTest.keyClicks(e, "500")
        QTest.keyClick(e, Qt.Key_Return)
        self.assertEqual(e.result(), QDialog.Accepted)

    def test_cancel_button_rejects(self):
        d = self.dialog(pump=3)
        d.btn_cancel.click()
        self.assertEqual(d.result(), QDialog.Rejected)
        self.assertFalse(d.isVisible())

    def test_full_tank_button_cash_activates_accepted(self):
        d = self.dialog(pump=3)
        d.btn_full.click()
        self.assertTrue(d.btn_full.isChecked())
        self.assertTrue(d.field_accepted.property("active"))
        self.assertFalse(d.field_order.property("active"))
        QTest.keyClicks(d, "2000")
        self.assertEqual(d.field_accepted.text(), "2 000")
        self.assertEqual(d.field_order.text(), "Полный бак")
        d.btn_full.click()                              # повторное нажатие не снимает полный бак
        self.assertTrue(d.btn_full.isChecked())

    def test_full_tank_f11_cash_framed_accepted(self):
        d = self.dialog(pump=3, full_tank=True)
        self.assertTrue(d.field_accepted.property("active"))
        self.assertTrue(d.btn_full.isChecked())

    def test_no_change_disabled_in_full_tank(self):
        d = self.dialog(pump=3)
        self.assertTrue(d.btn_no_change.isEnabled())
        d.btn_full.click()
        self.assertFalse(d.btn_no_change.isEnabled())
        self.press(d, "5")
        self.assertFalse(d.btn_no_change.isEnabled())
        QTest.mouseClick(d.field_order, Qt.LeftButton)
        self.press(d, "5")                              # набор числа в поле заказа снимает полный бак
        self.assertTrue(d.btn_no_change.isEnabled())

    def test_summary_names_fuel_in_dialog(self):
        d = self.dialog(pump=1)
        d.fuel_buttons["АИ-92"].click()
        self.press(d, "1", "0", "0", "0")
        self.assertEqual(d.sum_label.text(), "1 000 ₽ ≈ 16,26 л АИ-92")

    def test_full_tank_shown_in_field(self):
        d = self.dialog(pump=3, full_tank=True)
        self.assertEqual(d.field_order.text(), "Полный бак")
        self.assertIn("Укажите принятую сумму", d.change_label.text())


class WorkstationOrderFlowTests(unittest.TestCase):
    """Решения контролёра: полный бак за наличные через «Принято», красное op:{pump} вместо тишины."""

    def setUp(self):
        cfg = config()
        j = Journal(":memory:")
        _journals.append(j)
        self.st = Station(cfg, j)
        self.w = Workstation(self.st, cfg, j)
        self.w.resize(1280, 1024)
        self.w.show()
        self.st.poll_once()

    def tearDown(self):
        close_ws(self.w)
        app.processEvents()

    def keys(self, *seq):
        for k in seq:
            for ch in ([k] if not isinstance(k, str) else k):
                QTest.keyClick(self.w.basis_dialog or self.w.order_dialog or self.w, ch)
        self.w.wait_idle()

    def red(self):
        return {m.key: m.text for m in self.w.board.active(self.w.clock())}

    def test_cash_full_tank_via_accepted(self):
        from azsfront.protocols.common import PresetKind
        self.keys("3", Qt.Key_F11, Qt.Key_Return, Qt.Key_Return)
        d = self.w.order_dialog
        self.assertIsNotNone(d)
        self.assertEqual(d.err_label.text(), "Укажите принятую сумму")
        self.keys("2000", Qt.Key_Return)
        self.assertIsNone(self.w.order_dialog)
        o = self.st.find(3, 1).order
        self.assertEqual(o.kind, PresetKind.MONEY)
        self.assertEqual(o.value, 2000)
        self.assertEqual(o.accepted, 2000)

    def test_f11_cash_typing_goes_to_accepted_not_order(self):
        from azsfront.protocols.common import PresetKind
        self.keys("3", Qt.Key_F11, Qt.Key_Return)
        self.assertTrue(self.w.order_dialog.field_accepted.property("active"))
        self.keys("2000", Qt.Key_Return)
        self.assertIsNone(self.w.order_dialog)
        o = self.st.find(3, 1).order
        self.assertEqual((o.kind, o.value, o.accepted), (PresetKind.MONEY, 2000, 2000))

    def test_accepted_dialog_with_error_posts_red(self):
        self.keys("3", Qt.Key_Return, Qt.Key_Return)
        self.w.order_dialog.done(QDialog.Accepted)       # закрыто «успешно», а заказ не набран
        self.w.wait_idle()
        self.assertIsNone(self.st.find(3, 1).order)
        self.assertIn("Введите сумму", self.red().get("op:3", ""))

    def test_post_rechecked_after_basis_chosen(self):
        self.keys("3", Qt.Key_Return)
        self.assertIsNotNone(self.w.basis_dialog)
        self.st.find(3, 1).status.state = State.FUELING       # пока выбирали основание, колонка занялась
        self.keys(Qt.Key_Return)
        self.assertIsNone(self.w.order_dialog)
        self.assertIn("колонка занята", self.red().get("op:3", ""))

    def test_existing_order_rechecked_after_basis_chosen(self):
        self.keys("3", Qt.Key_Return)
        from azsfront.protocols.common import PresetKind
        self.st.preset(self.st.find(3, 1), PresetKind.MONEY, 100)
        self.keys(Qt.Key_Return)
        self.assertIsNone(self.w.order_dialog)
        self.assertEqual(self.red().get("op:3"), "ТРК 3: уже есть заказ")


if __name__ == "__main__":
    unittest.main()
