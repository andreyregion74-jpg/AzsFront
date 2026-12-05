import json
import unittest
from decimal import Decimal

from azsfront.kassa.model import (KassaError, KassaStatus, PayMethod, Payment, Receipt, ReceiptKind, ReceiptLine,
                                  ReceiptResult)

D = Decimal


def receipt(amount="882.60", cash="1000", card=None) -> Receipt:
    pays = [Payment("cash", D(cash))]
    if card is not None:
        pays.append(Payment("cashless", D(card)))
    return Receipt(ReceiptKind.SELL, "ОСН", "Иванов И. И.", "740000000000",
                   [ReceiptLine("АИ-92", D("61.50"), D("14.351"), D(amount), 1, "подакцизный товар", 1)],
                   pays, fact=True, entity_name="ООО «Тест»", entity_inn="7400000000")


class ModelTest(unittest.TestCase):
    def test_roundtrip_json(self):
        r = receipt(card="0.60")
        back = Receipt.from_dict(json.loads(json.dumps(r.to_dict())))
        self.assertEqual(back, r)
        self.assertIsInstance(back.lines[0].price, Decimal)
        self.assertIs(back.lines[0].pay_method, PayMethod.FULL)
        self.assertIs(back.kind, ReceiptKind.SELL)
        res = ReceiptResult(3, "0123456789", 7, 2, "2026-10-20T10:00:00", "текст")
        self.assertEqual(ReceiptResult.from_dict(json.loads(json.dumps(res.to_dict()))), res)

    def test_discount_kopecks(self):
        line = ReceiptLine("АИ-92", D("61.50"), D("16.261"), D("1000.00"), 1, "товар", 1)
        self.assertEqual(line.discount, D("0.05"))

    def test_change(self):
        r = receipt()
        self.assertEqual(r.total, D("882.60"))
        self.assertEqual(r.paid, D("1000"))
        self.assertEqual(r.change, D("117.40"))

    def test_pay_method_tags(self):
        self.assertEqual(PayMethod.FULL.tag, 4)
        self.assertEqual(PayMethod.ADVANCE.tag, 3)

    def test_error_text_default(self):
        self.assertEqual(str(KassaError("no_paper")), "Кончилась бумага в кассе")
        e = KassaError("bad_receipt", "Не указан кассир")
        self.assertEqual((e.code, str(e)), ("bad_receipt", "Не указан кассир"))

    def test_over_24h(self):
        self.assertTrue(KassaStatus(True, True, shift_hours=24.0).shift_over_24h)
        self.assertFalse(KassaStatus(True, True, shift_hours=23.9).shift_over_24h)
        self.assertFalse(KassaStatus(True, False, shift_hours=30).shift_over_24h)

    def test_status_roundtrip(self):
        s = KassaStatus(True, True, 5, "2026-10-20T08:00:00", 2.5, 3, D("1500.00"), model="Эмулятор")
        self.assertEqual(KassaStatus.from_dict(json.loads(json.dumps(s.to_dict()))), s)


if __name__ == "__main__":
    unittest.main()
