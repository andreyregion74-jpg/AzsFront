import copy
import time
import unittest
from decimal import Decimal

from azsfront.controller import Journal
from azsfront.kassa.emul import EmulKassa
from azsfront.controller import AFTER_EMERGENCY_CHECK
from azsfront.kassa.fuel import AFTER_EMERGENCY_TEXT, MISSING_TEXT, TIMEOUT_TEXT, FuelReceipts
from azsfront.kassa.journal import CHOICE, ERROR, NO_RECEIPT, PENDING, PRINTED, ReceiptJournal
from azsfront.kassa.service import KassaService
from azsfront.shift.journal import ShiftJournal

D = Decimal

CONFIG = {
    "legal_entities": [{"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}],
    "fuels": [{"name": "АИ-92", "legal_entity": 1, "tax_group": 1, "subject": "подакцизный товар", "section": 1},
              {"name": "ДТ", "legal_entity": None, "tax_group": 2, "subject": "подакцизный товар", "section": 2}],
    "payments": {
        "наличные": {"kind": "cash", "default": True, "receipt": True, "allow_no_receipt": False},
        "наличные с выбором": {"kind": "cash", "receipt": True, "allow_no_receipt": True},
        "банковская карта": {"kind": "cashless", "receipt": True, "allow_no_receipt": False},
        "ведомость": {"kind": "cashless", "receipt": False},
        "технологический отпуск": {"tech": True},
    },
    "workstation": {"cashier": "Иванов И. И.", "cashier_inn": "740000000000"},
    "kassa": {"driver": "emul", "legal_entity": 1},
}


class SlowKassa(EmulKassa):
    def sell(self, receipt):
        time.sleep(0.2)
        return super().sell(receipt)


class FuelReceiptsTest(unittest.TestCase):
    def setUp(self):
        self.journal = Journal(":memory:")
        self.rj = ReceiptJournal(self.journal)
        self.kassa = EmulKassa()
        self.svc = None
        self.events = []

    def tearDown(self):
        if self.svc is not None:
            self.svc.stop()
        self.journal.close()

    def make(self, config=None, kassa=None, service=True, shifts=None) -> FuelReceipts:
        if service:
            self.svc = KassaService(kassa or self.kassa)
            self.svc.start()
        fr = FuelReceipts(config or CONFIG, self.rj, self.svc, shifts=shifts)
        fr.on_event = lambda kind, data: self.events.append((kind, data))
        return fr

    def fill(self, volume="10.00", price="61.50", amount="615.00", payment="наличные", fuel="АИ-92",
             prepaid="", accepted="", pump=1, base_price="") -> dict:
        row = {"pump": pump, "nozzle": 1, "fuel": fuel, "price": price, "volume": volume, "amount": amount,
               "prepaid": prepaid, "accepted": accepted, "payment": payment, "base_price": base_price}
        with self.journal.lock:
            cur = self.journal.db.execute(
                f"INSERT INTO fills ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
            self.journal.db.commit()
        return {**row, "id": cur.lastrowid}

    def wait(self):
        self.assertTrue(self.svc.wait_idle())

    def test_full_fill_cash(self):
        fr = self.make()
        rid = fr.on_fill(self.fill(accepted="1000"))
        self.wait()
        row = self.rj.get(rid)
        self.assertEqual(row["state"], PRINTED)
        text = self.kassa.printed[-1]
        self.assertIn("НАЛИЧНЫМИ 615.00", text)             # чек по факту: принятое и сдача не печатаются
        self.assertNotIn("СДАЧА", text)
        self.assertNotIn("СКИДКА", text)
        self.assertIn("СНО ОСН", text)
        self.assertIn("ООО «Ромашка»", text)
        self.assertIn("Кассир Иванов И. И. ИНН 740000000000", text)
        self.assertIn(("printed", rid), self.events)

    def test_cashier_from_shift(self):
        sj = ShiftJournal(self.journal)
        fr = self.make(shifts=sj)
        fr.on_fill(self.fill(accepted="1000"))              # смены нет — кассир из настроек
        self.wait()
        self.assertIn("Кассир Иванов И. И. ИНН 740000000000", self.kassa.printed[-1])
        sj.open("Петров П.П.", "740011112222", "2026-10-21T08:00:00")
        fr.on_fill(self.fill(accepted="1000"))
        self.wait()
        self.assertIn("Кассир Петров П.П. ИНН 740011112222", self.kassa.printed[-1])

    def test_cashier_without_shift_is_logged_user(self):
        sj = ShiftJournal(self.journal)
        fr = self.make(shifts=sj)
        fr.who = lambda: ("Сидоров С.С.", "740000000002")
        fr.on_fill(self.fill(accepted="1000"))              # смены нет — вошедший, а не настройки
        self.wait()
        self.assertIn("Кассир Сидоров С.С. ИНН 740000000002", self.kassa.printed[-1])

    def test_retry_keeps_old_cashier(self):
        sj = ShiftJournal(self.journal)
        sid = sj.open("Петров П.П.", "740011112222", "2026-10-21T08:00:00").id
        fr = self.make(shifts=sj)
        rid = fr.on_fill(self.fill(accepted="1000", payment="наличные с выбором"))   # чек ждёт выбора
        self.assertEqual(self.rj.get(rid)["state"], CHOICE)
        sj.close(sid, "Петров П.П.", "740011112222", "2026-10-21T20:00:00", False, None)
        sj.open("Сидоров С.С.", "", "2026-10-22T08:00:00")
        fr.print_receipt(rid)
        self.wait()
        self.assertIn("Кассир Петров П.П. ИНН 740011112222", self.kassa.printed[-1])

    def test_rounding_discount(self):
        fr = self.make()
        fr.on_fill(self.fill(volume="16.261", amount="1000.00", prepaid="1000.00"))
        self.wait()
        self.assertIn("СКИДКА 0.05", self.kassa.printed[-1])

    def test_underfill_no_change(self):
        """Недолив за наличные: в чеке — на сколько заправился, без предоплаты и сдачи (возврат — по журналу)."""
        fr = self.make()
        fr.on_fill(self.fill(volume="14.352", amount="882.60", prepaid="1000.00"))
        self.wait()
        self.assertIn("НАЛИЧНЫМИ 882.60", self.kassa.printed[-1])
        self.assertNotIn("СДАЧА", self.kassa.printed[-1])

    def test_cashless_exact(self):
        fr = self.make()
        fr.on_fill(self.fill(payment="банковская карта", prepaid="1000.00"))
        self.wait()
        self.assertIn("БЕЗНАЛИЧНЫМИ 615.00", self.kassa.printed[-1])
        self.assertNotIn("СДАЧА", self.kassa.printed[-1])

    def test_no_choice_by_default(self):
        fr = self.make()
        rid = fr.on_fill(self.fill())
        self.assertIn(self.rj.get(rid)["state"], (PENDING, PRINTED))
        self.assertIsNone(fr.waiting(1))

    def test_choice_when_allowed(self):
        fr = self.make()
        rid = fr.on_fill(self.fill(payment="наличные с выбором"))
        self.assertEqual(self.rj.get(rid)["state"], CHOICE)
        self.assertEqual(fr.waiting(1), rid)
        self.assertIn(("choice", 1), self.events)
        self.assertEqual(self.kassa.printed, [])
        fr.print_receipt(rid)
        self.wait()
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        self.assertIsNone(fr.waiting(1))

    def test_no_receipt_operator(self):
        fr = self.make()
        rid = fr.on_fill(self.fill(payment="наличные с выбором"))
        fr.no_receipt(rid)
        row = self.rj.get(rid)
        self.assertEqual((row["state"], row["decided_by"]), (NO_RECEIPT, "operator"))
        self.assertIn(("cleared", rid), self.events)
        self.assertEqual(self.kassa.printed, [])

    def test_tech_and_no_receipt_basis(self):
        fr = self.make()
        self.assertIsNone(fr.on_fill(self.fill(payment="технологический отпуск")))
        self.assertIsNone(fr.on_fill(self.fill(payment="ведомость")))
        self.assertEqual(self.rj.unfinished(), [])
        self.assertFalse(fr.basis_needs_receipt("ведомость"))
        self.assertTrue(fr.basis_needs_receipt("наличные"))

    def test_no_kassa(self):
        fr = self.make(service=False)
        self.assertFalse(fr.enabled)
        self.assertIsNone(fr.on_fill(self.fill()))
        self.assertFalse(fr.basis_needs_receipt("наличные"))

    def test_foreign_entity(self):
        cfg = copy.deepcopy(CONFIG)
        cfg["legal_entities"].append({"code": 2, "name": "ИП Петров", "inn": "740000000001", "tax_system": "УСН доход"})
        cfg["fuels"][0]["legal_entity"] = 2
        fr = self.make(cfg)
        rid = fr.on_fill(self.fill())
        row = self.rj.get(rid)
        self.assertEqual(row["state"], ERROR)
        self.assertEqual(row["error_text"], "Нет кассы для юрлица «ИП Петров» (топливо АИ-92)")
        self.assertIn(("failed", (rid, 1, row["error_text"])), self.events)

    def test_empty_fuel_entity(self):
        fr = self.make()                                        # одно юрлицо: пустое у ДТ — юрлицо кассы
        rid = fr.on_fill(self.fill(fuel="ДТ", price="74.90", amount="749.00"))
        self.wait()
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        cfg = copy.deepcopy(CONFIG)
        cfg["legal_entities"].append({"code": 2, "name": "ИП Петров", "inn": "1", "tax_system": "ОСН"})
        fr2 = FuelReceipts(cfg, self.rj, self.svc)
        rid2 = fr2.on_fill(self.fill(fuel="ДТ", price="74.90", amount="749.00"))
        self.assertEqual(self.rj.get(rid2)["error_text"], "Нет кассы для юрлица «не задано» (топливо ДТ)")

    def test_missing_requisites(self):
        cases = {"tax_group": "У топлива АИ-92 не задана налоговая группа",
                 "subject": "У топлива АИ-92 не задан признак предмета расчёта",
                 "section": "У топлива АИ-92 не задана секция"}
        for key, text in cases.items():
            with self.subTest(key):
                cfg = copy.deepcopy(CONFIG)
                cfg["fuels"][0][key] = None
                fr = FuelReceipts(cfg, self.rj, KassaService(self.kassa))
                rid = fr.on_fill(self.fill())
                self.assertEqual(self.rj.get(rid)["error_text"], text)
        cfg = copy.deepcopy(CONFIG)
        cfg["workstation"]["cashier"] = ""
        rid = FuelReceipts(cfg, self.rj, KassaService(self.kassa)).on_fill(self.fill())
        self.assertEqual(self.rj.get(rid)["error_text"], "Не указан кассир: войдите (кнопка «Пароль»)")
        cfg = copy.deepcopy(CONFIG)
        cfg["fuels"] = []
        rid = FuelReceipts(cfg, self.rj, KassaService(self.kassa)).on_fill(self.fill())
        self.assertEqual(self.rj.get(rid)["error_text"], "У топлива АИ-92 не задана налоговая группа")

    def test_discount_from_base_price(self):
        fr = self.make()
        row = self.fill(volume="25", price="59.70", amount="1492.50", base_price="61.50")
        rc = fr.build(row, "наличные")
        self.assertEqual((rc.lines[0].price, rc.lines[0].amount, rc.lines[0].discount),
                         (Decimal("61.50"), Decimal("1492.50"), Decimal("45.00")))
        fr.on_fill(row)
        self.wait()
        self.assertIn("СКИДКА 45.00", self.kassa.printed[-1])

    def test_no_base_price_no_discount(self):
        fr = self.make()
        for bp in ("", None):
            row = self.fill(volume="25", price="59.70", amount="1492.50")
            row["base_price"] = bp
            rc = fr.build(row, "наличные")
            self.assertEqual((rc.lines[0].price, rc.lines[0].discount), (Decimal("59.70"), Decimal("0")))

    def test_amount_above_price_qty(self):
        fr = self.make()
        rid = fr.on_fill(self.fill(volume="10.00", amount="615.02"))
        row = self.rj.get(rid)
        self.assertEqual((row["state"], row["error_text"]), (ERROR, "Сумма налива больше цены × литры — проверьте налив"))
        self.assertEqual(self.kassa.printed, [])

    def test_fail_then_retry(self):
        fr = self.make()
        self.wait()                                     # первый опрос состояния службы прошёл
        self.kassa.fail_next("no_paper")
        rid = fr.on_fill(self.fill())
        self.wait()
        self.assertEqual(self.rj.get(rid)["state"], ERROR)
        self.assertIn(("failed", (rid, 1, "Кончилась бумага в кассе")), self.events)
        self.assertEqual([r["id"] for r in fr.unprinted()], [rid])
        fr.print_receipt(rid)
        self.wait()
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        self.assertEqual(fr.unprinted(), [])

    def test_fill_without_order_goes_choice(self):
        fr = self.make()
        rid = fr.on_fill(self.fill(payment=""))
        row = self.rj.get(rid)
        self.assertEqual((row["state"], row["payment"]), (CHOICE, "наличные"))
        fr.print_receipt(rid)
        self.wait()
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        self.assertIn("НАЛИЧНЫМИ 615.00", self.kassa.printed[-1])

    def test_two_fills_slow_kassa(self):
        self.kassa = SlowKassa()
        fr = self.make()
        a = fr.on_fill(self.fill(pump=1))
        b = fr.on_fill(self.fill(pump=2))
        self.wait()
        ra, rb = self.rj.get(a), self.rj.get(b)
        self.assertEqual((ra["state"], rb["state"]), (PRINTED, PRINTED))
        self.assertEqual(rb["fd"], ra["fd"] + 1)

    def test_blocks_z(self):
        fr = self.make()
        self.assertFalse(fr.blocks_z())
        rid = fr.on_fill(self.fill(payment="наличные с выбором"))
        self.assertTrue(fr.blocks_z())
        fr.no_receipt(rid)
        self.assertFalse(fr.blocks_z())

    # ревью: нулевой налив, налив после аварийного сброса, чужое исключение, таймаут печати, потерянные записи
    def test_zero_fill_no_receipt(self):
        fr = self.make()
        self.assertIsNone(fr.on_fill(self.fill(volume="0.00", amount="0.00", prepaid="615.00")))
        self.assertEqual(self.rj.since(""), [])

    def test_after_emergency_fill_is_error_not_choice(self):
        fr = self.make()
        row = {**self.fill(payment=""), "counter_check": AFTER_EMERGENCY_CHECK}
        rid = fr.on_fill(row)
        r = self.rj.get(rid)
        self.assertEqual(r["state"], ERROR)
        self.assertEqual(r["error_text"], AFTER_EMERGENCY_TEXT)
        self.assertIsNone(fr.waiting(1))

    def test_unexpected_exception_recorded(self):
        cfg = copy.deepcopy(CONFIG)
        cfg["fuels"][0]["tax_group"] = "abc"
        fr = self.make(cfg)
        rid = fr.on_fill(self.fill())
        r = self.rj.get(rid)
        self.assertEqual(r["state"], ERROR)
        self.assertTrue(r["error_text"].startswith("Чек не собран: "), r["error_text"])

    def test_timeout_then_retry_prints_once(self):
        self.kassa = SlowKassa()
        self.svc = KassaService(self.kassa, timeout=0.1)
        self.svc.start()
        fr = FuelReceipts(CONFIG, self.rj, self.svc)
        self.assertTrue(self.svc.wait_idle())
        rid = fr.on_fill(self.fill())
        self.assertTrue(self.svc.wait_idle())
        r = self.rj.get(rid)
        self.assertEqual((r["state"], r["error_code"]), (ERROR, "timeout"))
        self.assertEqual(r["error_text"], TIMEOUT_TEXT)
        fr.print_receipt(rid)                                   # оператор сразу жмёт «Повторить»
        self.assertTrue(self.svc.wait_idle(3))
        time.sleep(0.3)
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        self.assertEqual(sum("КАССОВЫЙ ЧЕК" in t for t in self.kassa.printed), 1)

    def test_late_print_marks_printed(self):
        self.kassa = SlowKassa()
        self.svc = KassaService(self.kassa, timeout=0.1)
        self.svc.start()
        fr = FuelReceipts(CONFIG, self.rj, self.svc)
        self.assertTrue(self.svc.wait_idle())
        rid = fr.on_fill(self.fill())
        deadline = time.monotonic() + 2
        while self.rj.get(rid)["state"] != PRINTED and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)

    def test_missing_receipts_restored(self):
        fr = self.make()
        self.fill()                                             # до первого чека — касса ещё не работала
        fr.on_fill(self.fill())
        self.wait()
        lost = self.fill(pump=2)                                # налив записан, а запись о чеке потеряна
        self.fill(payment="технологический отпуск")
        self.fill(amount="0.00", volume="0.00")
        rids = fr.restore_missing()
        self.assertEqual(len(rids), 1)
        r = self.rj.get(rids[0])
        self.assertEqual((r["fill_id"], r["state"], r["pump"]), (lost["id"], ERROR, 2))
        self.assertEqual(r["error_text"], MISSING_TEXT)
        self.assertEqual(fr.restore_missing(), [])


if __name__ == "__main__":
    unittest.main()
