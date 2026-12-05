import unittest
from decimal import Decimal

from azsfront.bases import Basis, ws_settings
from azsfront.discounts.model import Discount, Step
from azsfront.protocols.common import PresetKind
from azsfront.ui.orderlogic import OrderDraft, Unit, reorder_from

BASIS = Basis("наличные", "НАЛ", default=True)
DT = ("ДТ", Decimal("74.90"))
AI95 = ("АИ-95", Decimal("62.10"))


def draft(fuels=(DT,), unit=None, pre=None, ws=None):
    return OrderDraft(list(fuels), ws_settings({"workstation": ws or {}}), BASIS, unit, pre)


def typed(d, s):
    for ch in s:
        d.type_key(ch)
    return d


class OrderDraftTests(unittest.TestCase):
    def test_toggle_keeps_number_and_shows_rubles(self):
        d = typed(draft(unit=Unit.LITERS), "40")
        self.assertEqual(d.summary(), "40 л = 2 996,00 ₽")
        d = typed(draft(), "40")
        d.toggle_unit()
        self.assertEqual(d.unit, Unit.LITERS)
        self.assertEqual(d.text, "40")
        self.assertEqual(d.summary(), "40 л = 2 996,00 ₽")

    def test_summary_money_shows_liters(self):
        self.assertEqual(typed(draft(), "1000").summary(), "1 000 ₽ ≈ 13,35 л ДТ")

    def test_summary_money_names_chosen_fuel(self):
        d = typed(draft(fuels=(DT, AI95), pre="АИ-95"), "1000")
        self.assertEqual(d.summary(), "1 000 ₽ ≈ 16,10 л АИ-95")

    def test_full_tank_cash_activates_accepted_field(self):
        d = draft()
        d.set_full_tank()
        self.assertEqual(d.active, "accepted")
        typed(d, "2000")
        self.assertEqual(d.accepted_text, "2000")
        self.assertTrue(d.full_tank)
        self.assertEqual(d.text, "")

    def test_full_tank_non_cash_keeps_order_field(self):
        card = OrderDraft([DT], ws_settings({"workstation": {}}), Basis("карта", "БК"))
        card.set_full_tank()
        self.assertEqual(card.active, "order")

    def test_backspace_char_is_ascii_8(self):
        d = typed(draft(), "125")
        d.type_key("")
        self.assertEqual(d.text, "12")

    def test_summary_keeps_typed_decimals(self):
        d = typed(draft(unit=Unit.LITERS), "12,5")
        self.assertEqual(d.summary(), "12,5 л = 936,25 ₽")
        self.assertEqual(typed(draft(unit=Unit.LITERS), "12,").summary(), "12 л = 898,80 ₽")

    def test_summary_empty_without_value_or_fuel(self):
        self.assertEqual(draft().summary(), "")
        self.assertEqual(typed(draft(fuels=(DT, AI95)), "40").summary(), "")

    def test_new_draft_starts_in_default_unit(self):
        ws = ws_settings({})
        d = OrderDraft([DT], ws, BASIS)
        d.toggle_unit()
        self.assertEqual(d.unit, Unit.LITERS)
        self.assertEqual(OrderDraft([DT], ws, BASIS).unit, Unit.MONEY)

    def test_quick_values_follow_unit(self):
        d = draft()
        self.assertEqual(d.quick_values(), [500, 1000, 2000])
        d.toggle_unit()
        self.assertEqual(d.quick_values(), [10, 20, 40])

    def test_set_quick(self):
        d = typed(draft(), "7")
        d.set_quick(500)
        self.assertEqual(d.text, "500")
        self.assertEqual(d.as_preset(), (PresetKind.MONEY, Decimal("500.00")))

    def test_liters_over_threshold_need_confirm(self):
        self.assertTrue(typed(draft(unit=Unit.LITERS), "151").needs_confirm())
        self.assertFalse(typed(draft(unit=Unit.LITERS), "150").needs_confirm())
        self.assertFalse(typed(draft(), "1000").needs_confirm())

    def test_bad_input(self):
        d = draft()
        self.assertEqual(d.error(), "Введите сумму")
        typed(d, "0")
        self.assertEqual(d.error(), "Сумма должна быть больше нуля")
        d = typed(draft(), "12,5")
        self.assertEqual(d.value(), Decimal("12.5"))
        d = typed(draft(), "1000.555")
        self.assertEqual(d.as_preset()[1], Decimal("1000.56"))
        d = typed(draft(), "abc")
        self.assertEqual(d.text, "")
        d = typed(draft(), "12345678")
        self.assertEqual(d.text, "1234567")
        self.assertEqual(d.error(), "")

    def test_separator_and_backspace(self):
        d = typed(draft(), "1,2,3")
        self.assertEqual(d.text, "1,23")
        d = typed(draft(), ",5")
        self.assertEqual(d.value(), Decimal("0.5"))
        d = typed(draft(), "05")
        self.assertEqual(d.text, "5")
        d = typed(draft(), "12,5")
        d.type_key("\b")
        d.type_key("\b")
        d.type_key("\b")
        self.assertEqual(d.text, "1")
        d.type_key("\b")
        d.type_key("\b")
        self.assertEqual(d.text, "")
        self.assertIsNone(d.value())

    def test_lone_separator_becomes_zero(self):
        d = typed(draft(), ",")
        self.assertEqual(d.text, "0,")
        self.assertEqual(d.error(), "Сумма должна быть больше нуля")

    def test_liters_preset_rounding(self):
        d = typed(draft(unit=Unit.LITERS), "10.005")
        self.assertEqual(d.as_preset(), (PresetKind.VOLUME, Decimal("10.01")))

    def test_value_rounding_to_zero_is_error(self):
        self.assertEqual(typed(draft(), "0,001").error(), "Сумма должна быть больше нуля")
        self.assertEqual(typed(draft(unit=Unit.LITERS), "0,004").error(), "Сумма должна быть больше нуля")

    def test_everything_uses_the_rounded_value(self):
        d = typed(draft(unit=Unit.LITERS), "10,005")
        self.assertEqual(d.as_preset()[1], Decimal("10.01"))
        self.assertEqual(d.money_equiv(), Decimal("749.75"))  # 10,01 * 74,90
        self.assertEqual(d.summary(), "10,005 л = 749,75 ₽")
        self.assertFalse(typed(draft(unit=Unit.LITERS), "150,001").needs_confirm())
        self.assertEqual(typed(draft(), "2,675").as_preset()[1], Decimal("2.68"))

    def test_fuel_required_when_several(self):
        d = typed(draft(fuels=(DT, AI95)), "1000")
        self.assertIsNone(d.fuel)
        self.assertEqual(d.error(), "Выберите топливо")
        d = typed(draft(fuels=(DT, AI95), pre="АИ-95"), "1000")
        self.assertEqual(d.fuel, "АИ-95")
        self.assertEqual(d.error(), "")
        self.assertEqual(draft().fuel, "ДТ")

    def test_full_tank(self):
        d = OrderDraft([DT], ws_settings({}), Basis("карта", "Б/Н"))
        d.set_full_tank()
        self.assertTrue(d.full_tank)
        self.assertEqual(d.as_preset(), (PresetKind.FULL, Decimal(0)))
        self.assertEqual(d.error(), "")
        self.assertFalse(d.needs_confirm())
        d.type_key("5")
        self.assertFalse(d.full_tank)
        self.assertEqual(d.text, "5")


CARD = Basis("карта", "Б/Н")


class CashAcceptedTests(unittest.TestCase):
    def test_change_money(self):
        d = typed(draft(), "1000")
        d.switch_field()
        self.assertEqual(d.active, "accepted")
        typed(d, "5000")
        self.assertEqual(d.accepted_value(), Decimal("5000.00"))
        self.assertEqual(d.change(), Decimal("4000.00"))
        self.assertEqual(d.text, "1000")
        self.assertEqual(d.error(), "")

    def test_change_liters(self):
        d = typed(draft(unit=Unit.LITERS), "40")
        d.switch_field()
        typed(d, "3000")
        self.assertEqual(d.order_money(), Decimal("2996.00"))
        self.assertEqual(d.change(), Decimal("4.00"))

    def test_accepted_less_than_order(self):
        d = typed(draft(), "1000")
        d.switch_field()
        typed(d, "900")
        self.assertEqual(d.error(), "Принято меньше суммы заказа")

    def test_empty_accepted(self):
        d = typed(draft(), "1000")
        self.assertIsNone(d.accepted_value())
        self.assertIsNone(d.change())
        self.assertEqual(d.error(), "")

    def test_no_change(self):
        d = typed(draft(), "1000")
        d.set_no_change()
        self.assertEqual(d.change(), Decimal("0.00"))
        self.assertEqual(d.accepted_value(), Decimal("1000.00"))

    def test_accepted_quick(self):
        d = typed(draft(), "1000")
        self.assertEqual(d.quick_accepted(), [1000, 2000, 5000])
        d.set_accepted_quick(2000)
        self.assertEqual(d.change(), Decimal("1000.00"))

    def test_card_has_no_accepted(self):
        d = OrderDraft([DT], ws_settings({}), CARD)
        typed(d, "1000")
        self.assertFalse(d.cash)
        d.switch_field()
        self.assertEqual(d.active, "order")
        self.assertEqual(d.error(), "")

    def test_accepted_typing_rules(self):
        d = typed(draft(), "1000")
        d.switch_field()
        typed(d, "12,5,")
        self.assertEqual(d.accepted_text, "12,5")
        typed(d, "")
        self.assertEqual(d.accepted_text, "12,")
        d.switch_field()
        self.assertEqual(d.active, "order")

    def test_full_tank_cash_needs_accepted(self):
        d = draft()
        d.set_full_tank()
        self.assertEqual(d.error(), "Укажите принятую сумму")
        self.assertIsNone(d.change())
        d.switch_field()
        typed(d, "2000")
        self.assertEqual(d.error(), "")
        self.assertEqual(d.as_preset(), (PresetKind.MONEY, Decimal("2000.00")))
        self.assertIsNone(d.change())

    def test_full_tank_card(self):
        d = OrderDraft([DT], ws_settings({}), CARD)
        d.set_full_tank()
        self.assertEqual(d.error(), "")
        self.assertEqual(d.as_preset(), (PresetKind.FULL, Decimal(0)))

    def test_postpay_toggle_only_with_flag(self):
        d = draft()
        d.toggle_postpay()
        self.assertIs(d.postpay, False)
        pp = OrderDraft([DT], ws_settings({}), Basis("наличные", "НАЛ", postpay=True))
        self.assertIs(pp.postpay, False)
        pp.toggle_postpay()
        self.assertIs(pp.postpay, True)
        pp.toggle_postpay()
        self.assertIs(pp.postpay, False)

    def postpay_draft(self):
        d = OrderDraft([DT], ws_settings({}), Basis("наличные", "НАЛ", postpay=True))
        d.toggle_postpay()
        return d

    def test_postpay_full_tank_is_full_kind(self):
        d = self.postpay_draft()
        d.set_full_tank()
        self.assertEqual(d.error(), "")
        self.assertEqual(d.as_preset(), (PresetKind.FULL, Decimal(0)))
        self.assertIsNone(d.accepted_value() if d.cash else None)

    def test_postpay_no_accepted_required(self):
        d = typed(self.postpay_draft(), "500")
        self.assertEqual(d.error(), "")
        self.assertEqual(d.as_preset(), (PresetKind.MONEY, Decimal("500.00")))
        d.accepted_text = "100"                     # «Принято» при постоплате не участвует
        self.assertEqual(d.error(), "")
        self.assertIs(d.cash, False)


class ReorderFromTests(unittest.TestCase):
    ROW = {"preset_kind": PresetKind.VOLUME.value, "preset_value": "10.00", "volume": "6.50", "refund": "215.25", "paid": "",
           "underfilled": "1"}

    def test_reorder_from_volume(self):
        self.assertEqual(reorder_from(self.ROW), (Unit.LITERS, "3,5"))

    def test_reorder_from_money(self):
        row = {**self.ROW, "preset_kind": PresetKind.MONEY.value, "preset_value": "500.00", "refund": "246.00"}
        self.assertEqual(reorder_from(row), (Unit.MONEY, "246"))
        self.assertEqual(reorder_from({**row, "refund": "250.00"}), (Unit.MONEY, "250"))

    def test_reorder_none_for_full_and_postpay(self):
        self.assertIsNone(reorder_from({**self.ROW, "refund": "0.00"}))
        self.assertIsNone(reorder_from({**self.ROW, "refund": ""}))
        self.assertIsNone(reorder_from({**self.ROW, "paid": "0"}))
        self.assertIsNone(reorder_from({**self.ROW, "paid": "1"}))

    def test_reorder_none_without_station_underfill_flag(self):
        """Копеечный остаток денежной дозы (станция: недолива нет) и строки до миграции — не недолив."""
        money = {**self.ROW, "preset_kind": PresetKind.MONEY.value, "preset_value": "100.00", "refund": "0.37"}
        self.assertEqual(reorder_from({**money, "underfilled": "1"}), (Unit.MONEY, "0,37"))
        self.assertIsNone(reorder_from({**money, "underfilled": ""}))
        self.assertIsNone(reorder_from({**money, "underfilled": None}))
        self.assertIsNone(reorder_from({k: v for k, v in money.items() if k != "underfilled"}))

    def test_reorder_paid_null_is_like_empty(self):
        self.assertEqual(reorder_from({**self.ROW, "paid": None}), (Unit.LITERS, "3,5"))

    def test_reorder_broken_row_does_not_raise(self):
        self.assertIsNone(reorder_from({**self.ROW, "preset_value": "мусор"}))
        self.assertIsNone(reorder_from({**self.ROW, "preset_value": None}))
        self.assertIsNone(reorder_from({**self.ROW, "volume": ""}))


D1 = Discount(1, "Зелёные 80 к", True, (Step("*", Decimal("0"), "rub", Decimal("0.80")),))
D2 = Discount(2, "От 20 л", True, (Step("*", Decimal("20"), "rub", Decimal("1.00")),))
AI92 = ("АИ-92", Decimal("56.00"))


class DiscountDraftTests(unittest.TestCase):
    """Скидки основания в окне заказа (АИ-92 56,00; D1 0,80 ₽/л + D2 от 20 л ещё 1,00 ₽/л)."""

    def make(self, unit=Unit.LITERS, basis=BASIS, discounts=None):
        ds = [D1, D2] if discounts is None else discounts
        return OrderDraft([AI92], ws_settings({"workstation": {}}), basis, unit, None, ds)

    def test_liters_25_both_discounts(self):
        d = typed(self.make(), "25")
        self.assertEqual(d.sale_price(), Decimal("54.20"))
        self.assertEqual(d.price(), Decimal("56.00"))
        self.assertEqual(d.money_equiv(), Decimal("1355.00"))
        self.assertEqual(d.summary(), "25 л = 1 355,00 ₽")
        self.assertEqual(d.discount_text(), "Скидка: Зелёные 80 к, От 20 л — 54,20 ₽/л вместо 56,00")

    def test_money_1000_only_first_discount(self):
        d = typed(self.make(unit=Unit.MONEY), "1000")
        self.assertEqual(d.sale_price(), Decimal("55.20"))
        self.assertIn("18,12 л", d.summary())
        self.assertEqual(d.discount_text(), "Скидка: Зелёные 80 к — 55,20 ₽/л вместо 56,00")

    def test_no_discounts(self):
        d = typed(self.make(discounts=[]), "25")
        self.assertEqual(d.discount_text(), "")
        self.assertEqual(d.sale_price(), d.price())
        self.assertIsNone(d.pricing())
        self.assertEqual(OrderDraft([AI92], ws_settings({}), BASIS).discount_text(), "")

    def test_empty_value_quotes_at_zero_liters(self):
        self.assertEqual(self.make().sale_price(), Decimal("55.20"))

    def test_as_pricing_money_cascade(self):
        d = typed(self.make(unit=Unit.MONEY), "1150")
        self.assertEqual(d.as_pricing().price, Decimal("54.20"))
        self.assertEqual(d.as_preset(), (PresetKind.MONEY, Decimal("1150.00")))

    def test_as_pricing_cash_full_tank_is_full(self):
        d = self.make()
        d.set_full_tank()
        typed(d, "2000")
        self.assertEqual(d.as_preset(), (PresetKind.MONEY, Decimal("2000.00")))
        self.assertEqual(d.as_pricing().price, Decimal("55.20"))       # quote(FULL): цена при 0 л

    def test_accepted_checked_against_discounted_sum(self):
        d = typed(self.make(), "25")
        d.switch_field()
        typed(d, "1360")
        self.assertEqual(d.error(), "")
        d.accepted_text = "1354"
        self.assertEqual(d.error(), "Принято меньше суммы заказа")



class PriceStepDraftTests(unittest.TestCase):
    """Линия с 1 знаком цены: окно заказа считает по цене, как её примет колонка."""

    def test_sale_price_and_change_on_step(self):
        pct = Discount(3, "3 %", True, (Step("*", Decimal("0"), "pct", Decimal("3")),))
        d = OrderDraft([("АИ-92", Decimal("56.10"))], ws_settings({"workstation": {}}), BASIS, Unit.LITERS, None,
                       [pct], price_decimals=1)
        typed(d, "10")
        self.assertEqual(d.sale_price(), Decimal("54.5"))          # 54,417 → вверх до 0,1
        self.assertEqual(d.money_equiv(), Decimal("545.00"))
        self.assertEqual(d.as_pricing().price, Decimal("54.5"))
        d.accepted_text = "550"
        self.assertEqual(d.change(), Decimal("5.00"))
        d.accepted_text = "544,60"
        self.assertEqual(d.error(), "Принято меньше суммы заказа")


if __name__ == "__main__":
    unittest.main()
