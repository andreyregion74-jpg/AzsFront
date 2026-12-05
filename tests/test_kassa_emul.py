import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from azsfront.kassa.base import make_kassa
from azsfront.kassa.emul import EmulKassa
from azsfront.kassa.model import KassaError, Payment, Receipt, ReceiptKind, ReceiptLine

D = Decimal


def receipt(amount="882.60", qty="14.352", pays=(("cash", "1000"),), **line) -> Receipt:
    ln = dict(name="АИ-92", price=D("61.50"), qty=D(qty), amount=D(amount), tax_group=1,
              subject="подакцизный товар", section=1)
    ln.update(line)
    return Receipt(ReceiptKind.SELL, "ОСН", "Иванов И. И.", "740000000000", [ReceiptLine(**ln)],
                   [Payment(k, D(v)) for k, v in pays], fact=True, entity_name="ООО «Тест»",
                   entity_inn="7400000000")


class Clock:
    def __init__(self):
        self.t = datetime(2026, 10, 20, 8, 0, 0)

    def __call__(self):
        return self.t


class EmulTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.k = EmulKassa(now=self.clock)
        self.k.open()

    def code(self, fn, *args) -> str:
        with self.assertRaises(KassaError) as cm:
            fn(*args)
        return cm.exception.code

    def test_sell_cash_change(self):
        res = self.k.sell(receipt())
        self.assertEqual((res.fd, res.number), (2, 1))       # ФД 1 — открытие смены
        self.assertIn("КАССОВЫЙ ЧЕК / ПРИХОД", res.text)
        self.assertIn("НАЛИЧНЫМИ 1000.00", res.text)
        self.assertIn("СДАЧА 117.40", res.text)
        self.assertIn("ФП", res.text)
        self.assertEqual(len(res.fp), 10)
        self.assertEqual(self.k.status().cash, D("882.60"))
        self.assertEqual(self.k.printed[-1], res.text)

    def test_sell_cashless(self):
        res = self.k.sell(receipt(pays=(("cashless", "882.60"),)))
        self.assertIn("БЕЗНАЛИЧНЫМИ 882.60", res.text)
        self.assertNotIn("СДАЧА", res.text)
        self.assertEqual(self.k.status().cash, D("0"))

    def test_discount_printed(self):
        res = self.k.sell(receipt(amount="1000.00", qty="16.261"))
        self.assertIn("СКИДКА 0.05", res.text)

    def test_bad_receipts(self):
        cases = {
            "кассир": lambda: Receipt(ReceiptKind.SELL, "ОСН", "", "", receipt().lines, receipt().payments),
            "СНО": lambda: Receipt(ReceiptKind.SELL, "", "Иванов", "", receipt().lines, receipt().payments),
            "налоговая группа": lambda: receipt(tax_group=None),
            "предмет": lambda: receipt(subject=""),
            "секция": lambda: receipt(section=None),
            "безнал больше": lambda: receipt(pays=(("cashless", "900"),)),
            "оплата меньше": lambda: receipt(pays=(("cash", "800"),)),
            "скидка < 0": lambda: receipt(amount="900.00"),
            "без позиций": lambda: Receipt(ReceiptKind.SELL, "ОСН", "Иванов", "", [], receipt().payments),
        }
        for name, make in cases.items():
            with self.subTest(name):
                self.assertEqual(self.code(self.k.sell, make()), "bad_receipt")
        self.assertEqual(self.k.status().receipts_in_shift, 0)

    def test_auto_open_shift(self):
        self.assertFalse(self.k.status().shift_open)
        self.k.sell(receipt())
        st = self.k.status()
        self.assertTrue(st.shift_open)
        self.assertEqual((st.shift_no, st.receipts_in_shift), (1, 1))

    def test_shift_24h(self):
        self.k.sell(receipt())
        self.clock.t += timedelta(hours=24)
        self.assertTrue(self.k.status().shift_over_24h)
        self.assertEqual(self.code(self.k.sell, receipt()), "shift_24h")

    def test_x_z(self):
        self.k.sell(receipt())
        self.k.sell(receipt())
        x = self.k.report_x("Иванов", "")
        self.assertIn("X-ОТЧЁТ", x.text)
        self.assertTrue(self.k.status().shift_open)
        z = self.k.close_shift("Иванов", "")
        self.assertIn("Z-ОТЧЁТ", z.text)
        self.assertEqual(z.shift, 1)
        st = self.k.status()
        self.assertEqual((st.shift_open, st.receipts_in_shift), (False, 0))
        self.assertEqual(st.cash, D("1765.20"))                  # наличные Z не трогает
        self.assertEqual(self.code(self.k.close_shift, "Иванов", ""), "bad_receipt")
        self.k.open_shift("Иванов", "")
        self.assertEqual(self.k.status().shift_no, 2)
        self.assertEqual(self.code(self.k.open_shift, "Иванов", ""), "bad_receipt")

    def test_cash_in_out(self):
        self.k.cash_in(D("500"), "Иванов", "")
        self.k.cash_out(D("200"), "Иванов", "")
        self.assertEqual(self.k.status().cash, D("300"))
        self.assertEqual(self.code(self.k.cash_out, D("300.01"), "Иванов", ""), "bad_receipt")
        self.assertEqual(self.code(self.k.cash_in, D("0"), "Иванов", ""), "bad_receipt")

    def test_fail_next_and_mode(self):
        self.k.fail_next("no_paper")
        self.assertEqual(self.code(self.k.sell, receipt()), "no_paper")
        self.k.sell(receipt())
        self.k.fail_mode("offline")
        self.assertEqual(self.code(self.k.status), "offline")
        self.assertEqual(self.code(self.k.sell, receipt()), "offline")
        self.k.fail_mode(None)
        self.k.sell(receipt())

    def test_commands_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = Path(tmp) / "cmd.txt"
            k = EmulKassa(commands_file=str(cmd), now=self.clock)
            k.open()
            cmd.write_text("fail no_paper\n", encoding="utf-8")
            self.assertEqual(self.code(k.sell, receipt()), "no_paper")
            self.assertEqual(self.code(k.sell, receipt()), "no_paper")
            cmd.write_text("ok\n", encoding="utf-8")
            k.sell(receipt())
            self.assertEqual(cmd.read_text(encoding="utf-8"), "")

    def test_state_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, out = str(Path(tmp) / "st.json"), Path(tmp) / "out.txt"
            k = EmulKassa(state_file=state, receipts_file=str(out), now=self.clock)
            k.open()
            first = k.sell(receipt())
            k.close()
            k2 = EmulKassa(state_file=state, receipts_file=str(out), now=self.clock)
            k2.open()
            second = k2.sell(receipt())
            self.assertEqual((second.fd, second.number), (first.fd + 1, first.number + 1))
            self.assertEqual(k2.status().cash, D("1765.20"))
            self.assertEqual(out.read_text(encoding="utf-8").count("КАССОВЫЙ ЧЕК"), 2)

    def test_return_not_supported(self):
        r = receipt()
        r.kind = ReceiptKind.SELL_RETURN
        self.assertEqual(self.code(self.k.sell, r), "not_supported")

    def test_make_kassa(self):
        self.assertIsNone(make_kassa({}))
        self.assertIsNone(make_kassa({"driver": ""}))
        self.assertIsInstance(make_kassa({"driver": "emul"}), EmulKassa)
        with self.assertRaises(ValueError):
            make_kassa({"driver": "x"})


class ZeroReceiptTest(unittest.TestCase):
    def test_zero_receipt_rejected(self):
        k = EmulKassa()
        k.open()
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt(amount="0.00", qty="0.000"))
        self.assertEqual(cm.exception.code, "bad_receipt")


if __name__ == "__main__":
    unittest.main()
