"""Драйвер кассы Посцентр (Addin.DrvFR) на поддельном драйвере: последовательности вызовов по руководству 5.25."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_drvfr import FakeDrvFR  # noqa: E402
from azsfront.kassa.model import KassaError, Payment, Receipt, ReceiptKind, ReceiptLine
from azsfront.kassa.poscenter import SNO_CODES, SUBJECT_CODES, PoscenterKassa, split_line
from azsfront.protocols.common import money

D = Decimal
COM = {"connection": "com", "com_port": 7, "baudrate": 115200, "password": 30, "byte_timeout": 100,
       "cashless_summ": 2}


def make(mode=2, **params):
    fake = FakeDrvFR(mode)
    k = PoscenterKassa({**COM, **params}, bridge=fake, sleep=fake.sleeps.append)
    return k, fake


class ConnectTest(unittest.TestCase):
    def test_open_com(self):
        k, f = make()
        k.open()
        s = f.set_of("Connect")
        self.assertEqual((s["ConnectionType"], s["ComNumber"], s["BaudRate"], s["Timeout"], s["Password"]),
                         (0, 7, 6, 100, 30))

    def test_open_tcp(self):
        k, f = make(connection="tcp", ip="192.168.137.111", tcp_port=7778)
        k.open()
        s = f.set_of("Connect")
        self.assertEqual((s["ConnectionType"], s["IPAddress"], s["TCPPort"], s["UseIPAddress"]),
                         (6, "192.168.137.111", 7778, True))
        self.assertNotIn("ComNumber", s)

    def test_close_stops_bridge(self):
        k, f = make()
        k.open()
        k.close()
        self.assertTrue(f.stopped)


class StatusTest(unittest.TestCase):
    def test_status_mapping(self):
        cases = {2: (True, False), 3: (True, True), 4: (False, False), 8: (True, False)}
        for mode, (open_, over) in cases.items():
            with self.subTest(mode=mode):
                k, f = make(mode)
                st = k.status()
                self.assertTrue(st.online)
                self.assertEqual((st.shift_open, st.shift_over_24h), (open_, over))
        k, f = make()
        st = k.status()
        self.assertEqual((st.shift_no, st.receipts_in_shift, st.cash, st.paper, st.fn_full),
                         (7, 0, D("1500.00"), True, False))
        self.assertEqual(st.model, "Посцентр")
        for adv in (1, 2):
            with self.subTest(advanced=adv):
                k, f = make()
                f.advanced = adv
                self.assertFalse(k.status().paper)
        k, f = make()
        f.warn = 4
        self.assertTrue(k.status().fn_full)
        self.assertEqual(f.set_of("GetCashReg")["RegisterNumber"], 241)

    def test_continue_print_on_status(self):
        k, f = make()
        f.advanced = 3
        st = k.status()
        self.assertIn("ContinuePrint", f.methods())
        self.assertTrue(st.paper)


class ErrorTest(unittest.TestCase):
    def code(self, rc, text):
        k, f = make()
        f.fail("GetECRStatus", rc, text)
        with self.assertRaises(KassaError) as cm:
            k.status()
        return cm.exception

    def test_error_mapping(self):
        e = self.code(-3, "COM-порт занят другим приложением")
        self.assertEqual((e.code, e.text), ("offline", "COM-порт занят другим приложением"))
        self.assertEqual(self.code(-1, "Нет связи").code, "offline")
        self.assertEqual(self.code(107, "Нет чековой ленты").code, "no_paper")
        self.assertEqual(self.code(78, "Смена превысила 24 часа").code, "shift_24h")
        e = self.code(69, "Сумма всех типов оплаты меньше итога чека")
        self.assertEqual((e.code, e.text), ("bad_receipt", "Сумма всех типов оплаты меньше итога чека (код 69)"))

    def test_com_exception_is_bad_receipt(self):
        k, f = make()
        with self.assertRaises(KassaError) as cm:
            k._cmd("NoSuchMethod")
        self.assertEqual(cm.exception.code, "bad_receipt")
        self.assertIn("NoSuchMethod", cm.exception.text)

    def test_bridge_offline_passthrough(self):
        class Dead:
            def call(self, *a, **kw):
                raise KassaError("offline", "Посредник кассы завершился")

            def stop(self):
                pass

        k = PoscenterKassa(COM, bridge=Dead())
        with self.assertRaises(KassaError) as cm:
            k.status()
        self.assertEqual((cm.exception.code, cm.exception.text), ("offline", "Посредник кассы завершился"))



def receipt(amount="615.00", qty="10.000", price="61.50", pays=(("cash", "615.00"),), sno="ОСН", inn="740000000000",
            subject="подакцизный товар", tax_group=11) -> Receipt:
    line = ReceiptLine("АИ-92", D(price), D(qty), D(amount), tax_group, subject, 1)
    return Receipt(ReceiptKind.SELL, sno, "Иванов И. И.", inn, [line], [Payment(k, D(v)) for k, v in pays], fact=True)


class SplitTest(unittest.TestCase):
    def test_split_line(self):
        cases = [
            (("61.50", "10.000", "615.00"), [("61.50", "10.000", "615.00")]),
            (("61.50", "10.000", "614.99"), [("61.50", "10.000", "614.99")]),
            (("74.90", "0.500", "37.40"), [("74.80", "0.500", "37.40")]),
            (("61.50", "16.261", "1000.00"), [("61.49", "16.260", "999.82"), ("180.00", "0.001", "0.18")]),
            (("69.50", "7.200", "500.00"), [("69.44", "7.199", "499.89"), ("110.00", "0.001", "0.11")]),
        ]
        for (price, qty, amount), want in cases:
            with self.subTest(price=price, qty=qty, amount=amount):
                parts = split_line(D(price), D(qty), D(amount))
                self.assertEqual(parts, [tuple(D(x) for x in w) for w in want])
                self.assertEqual(sum(a for _, _, a in parts), D(amount))
                self.assertEqual(sum(q for _, q, _ in parts), D(qty))
                for pr, q, a in parts:
                    self.assertLessEqual(abs(money(pr * q) - a), D("0.01"))


class SellTest(unittest.TestCase):
    def test_sell_sequence(self):
        k, f = make()
        res = k.sell(receipt())
        self.assertEqual(f.methods(), ["GetECRStatus", "FNGetStatus", "FNOperation", "FNSendTag", "FNSendTag",
                                       "FNCloseCheckEx4", "FNGetCurrentSessionParams"])
        line = f.set_of("FNOperation")
        self.assertEqual((line["CheckType"], line["Price"], line["Quantity"], line["Summ1"], line["Summ1Enabled"],
                          line["TaxValueEnabled"], line["Tax1"], line["Department"], line["PaymentTypeSign"],
                          line["PaymentItemSign"], line["StringForPrinting"]),
                         (1, D("61.50"), D("10.000"), D("615.00"), True, False, 11, 1, 4, 2, "АИ-92"))
        tag0, tag1 = f.set_of("FNSendTag", 0), f.set_of("FNSendTag", 1)
        self.assertEqual((tag0["TagNumber"], tag0["TagType"], tag0["TagValueStr"]), (1021, 7, "Иванов И. И."))
        self.assertEqual((tag1["TagNumber"], tag1["TagValueStr"]), (1203, "740000000000"))
        close = f.set_of("FNCloseCheckEx4")
        self.assertEqual((close["Summ1"], close["Summ2"], close["Summ16"], close["TaxType"], close["RoundingSumm"],
                          close["TaxValue11"], close["StringForPrinting"]), (D("615.00"), 0, 0, 1, 0, 0, ""))
        self.assertEqual((res.fd, res.fp, res.shift, res.number), (101, "1234567890", 7, 1))
        self.assertIn("ФД 101", res.text)

    def test_no_inn_one_tag(self):
        k, f = make()
        k.sell(receipt(inn=""))
        self.assertEqual(f.methods().count("FNSendTag"), 1)

    def test_split_sent_as_two_operations(self):
        k, f = make()
        k.sell(receipt(amount="1000.00", qty="16.261", pays=(("cash", "1000.00"),)))
        self.assertEqual([(s["Price"], s["Quantity"], s["Summ1"]) for m, s in f.calls if m == "FNOperation"],
                         [(D("61.49"), D("16.260"), D("999.82")), (D("180.00"), D("0.001"), D("0.18"))])

    def test_cash_change(self):
        k, f = make()
        res = k.sell(receipt(pays=(("cash", "1000.00"),)))
        self.assertIn("СДАЧА 385.00", res.text)
        self.assertEqual(f.set_of("FNCloseCheckEx4")["Summ1"], D("1000.00"))

    def test_cashless_summ(self):
        for n in (2, 4):
            with self.subTest(summ=n):
                k, f = make(cashless_summ=n)
                k.sell(receipt(pays=(("cashless", "615.00"),)))
                close = f.set_of("FNCloseCheckEx4")
                self.assertEqual((close["Summ1"], close[f"Summ{n}"]), (0, D("615.00")))

    def test_sno_and_subject_codes(self):
        for sno, code in SNO_CODES.items():
            with self.subTest(sno=sno):
                k, f = make()
                k.sell(receipt(sno=sno))
                self.assertEqual(f.set_of("FNCloseCheckEx4")["TaxType"], code)
        for subject, code in SUBJECT_CODES.items():
            with self.subTest(subject=subject):
                k, f = make()
                k.sell(receipt(subject=subject))
                self.assertEqual(f.set_of("FNOperation")["PaymentItemSign"], code)

    def test_unknown_sno_rejected(self):
        k, f = make()
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt(sno="ЕНВД?"))
        self.assertEqual(cm.exception.code, "bad_receipt")
        self.assertNotIn("FNOperation", f.methods())

    def test_open_doc_cancelled_first(self):
        k, f = make(mode=8)
        k.sell(receipt())
        self.assertLess(f.methods().index("CancelCheck"), f.methods().index("FNOperation"))

    def test_closed_shift_opens(self):
        k, f = make(mode=4)
        res = k.sell(receipt())
        m = f.methods()
        self.assertLess(m.index("FNBeginOpenSession"), m.index("FNOpenSession"))
        self.assertLess(m.index("FNOpenSession"), m.index("FNOperation"))
        self.assertEqual(res.shift, 8)

    def test_over_24h(self):
        k, f = make(mode=3)
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "shift_24h")
        self.assertNotIn("FNOperation", f.methods())

    def test_operation_error_cancels(self):
        k, f = make()
        f.fail("FNOperation", 69, "что-то")
        with self.assertRaises(KassaError):
            k.sell(receipt())
        self.assertIn("CancelCheck", f.methods())
        self.assertNotIn("FNCloseCheckEx4", f.methods())

    def test_close_error_fd_grew_is_success(self):
        k, f = make()
        f.fail("FNCloseCheckEx4", -1, "Нет связи", grow_fd=True)
        res = k.sell(receipt())
        self.assertEqual(res.fd, 101)
        self.assertEqual(res.fp, "5555555555")                  # ФП — из FNFindDocument
        self.assertNotIn("CancelCheck", f.methods())
        self.assertEqual(f.methods().count("FNCloseCheckEx4"), 1)

    def test_close_error_fd_same_cancels(self):
        k, f = make()
        f.fail("FNCloseCheckEx4", 69, "Сумма всех типов оплаты меньше итога чека")
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "bad_receipt")
        self.assertIn("CancelCheck", f.methods())

    def test_close_bridge_timeout_fd_grew(self):
        k, f = make()
        real = f.call

        def call(method=None, set=None, get=()):
            if method == "FNCloseCheckEx4":
                real(method, set, get)
                raise KassaError("offline", "Касса не ответила за 15 с")
            return real(method, set, get)

        f.call = call
        res = k.sell(receipt())
        self.assertEqual(res.fd, 101)

    def test_no_paper_on_close_then_continue(self):
        k, f = make()
        f.fail("FNCloseCheckEx4", 107, "Нет чековой ленты", grow_fd=True, advanced=3)
        res = k.sell(receipt())
        self.assertEqual(res.fd, 101)
        st = k.status()
        self.assertIn("ContinuePrint", f.methods())
        self.assertTrue(st.paper)

    def test_return_not_supported(self):
        k, f = make()
        r = receipt()
        r.kind = ReceiptKind.SELL_RETURN
        with self.assertRaises(KassaError) as cm:
            k.sell(r)
        self.assertEqual(cm.exception.code, "not_supported")


class ShiftTest(unittest.TestCase):
    def test_open_shift_tags(self):
        k, f = make(mode=4)
        res = k.open_shift("Иванов И. И.", "740000000000")
        self.assertEqual(f.methods()[-6:], ["FNBeginOpenSession", "FNSendTag", "FNSendTag", "FNOpenSession",
                                            "FNGetStatus", "FNGetCurrentSessionParams"])
        self.assertEqual(res.fd, 101)
        self.assertEqual(res.shift, 8)
        k, f = make(mode=4)
        k.open_shift("Иванов И. И.", "")
        self.assertEqual(f.methods().count("FNSendTag"), 1)

    def test_close_shift_z(self):
        k, f = make()
        res = k.close_shift("Иванов И. И.", "")
        m = f.methods()
        self.assertLess(m.index("FNBeginCloseSession"), m.index("FNSendTag"))
        self.assertLess(m.index("FNSendTag"), m.index("FNCloseSession"))
        self.assertEqual((res.fd, res.shift), (101, 7))
        self.assertEqual(f.mode, 4)

    def test_report_x(self):
        k, f = make()
        res = k.report_x("Иванов И. И.", "")
        self.assertIn("PrintReportWithoutCleaning", f.methods())
        self.assertEqual(res.fd, 0)

    def test_cash_in_out(self):
        k, f = make()
        k.cash_in(D("500"), "Иванов И. И.", "")
        self.assertEqual(f.set_of("CashIncome")["Summ1"], D("500"))
        k.cash_out(D("200"), "Иванов И. И.", "")
        self.assertEqual(f.set_of("CashOutcome")["Summ1"], D("200"))
        self.assertEqual(f.cash, D("1800.00"))
        with self.assertRaises(KassaError) as cm:
            k.cash_out(D("100000"), "Иванов И. И.", "")
        self.assertEqual(cm.exception.code, "bad_receipt")

    def test_shift_not_open_retry(self):
        k, f = make(mode=4)
        f.fail("CashIncome", 61, "Смена не открыта – операция невозможна")
        k.cash_in(D("500"), "Иванов И. И.", "")
        m = f.methods()
        self.assertEqual(m.count("CashIncome"), 2)
        self.assertLess(m.index("FNOpenSession"), len(m) - 1 - m[::-1].index("CashIncome"))
        k, f = make(mode=4)
        f.fail("CashIncome", 61, "Смена не открыта")
        real = f.m_CashIncome
        f.m_CashIncome = lambda: (61, "Смена не открыта")
        with self.assertRaises(KassaError):
            k.cash_in(D("500"), "Иванов И. И.", "")
        f.m_CashIncome = real

    def test_cancel_receipt(self):
        k, f = make(mode=8)
        k.cancel_receipt()
        self.assertIn("CancelCheck", f.methods())
        self.assertEqual(f.mode, 2)


class ReviewFixesTest(unittest.TestCase):
    """Ревью шага 2: разбиение при округлении цены вверх, неизвестный исход закрытия, переподключение, коды."""

    def check_parts(self, price, qty, amount):
        parts = split_line(price, qty, amount)
        self.assertEqual(sum(a for _, _, a in parts), amount)
        self.assertEqual(sum(q for _, q, _ in parts), qty)
        for pr, q, a in parts:
            self.assertGreater(a, 0)
            self.assertGreater(pr, 0)
            self.assertLessEqual(abs(money(pr * q) - a), D("0.01"))

    def test_split_price_rounded_up(self):
        self.check_parts(D("55.00"), D("20.000"), D("1099.10"))

    def test_split_random(self):
        import random
        rng = random.Random(7)
        for _ in range(20000):
            price = D(rng.randint(3000, 15000)) / 100
            qty = D(rng.randint(1, 80000)) / 1000
            full = money(price * qty)
            amount = money(full * (1 - D(rng.randint(0, 500)) / 10000))
            if amount <= 0:
                continue
            with self.subTest(price=price, qty=qty, amount=amount):
                self.check_parts(price, qty, amount)

    def _close_unknown(self, f, close_code):
        real, seen = f.call, {"st": 0}

        def call(method=None, set=None, get=()):
            if method == "FNGetStatus":
                seen["st"] += 1
                if seen["st"] >= 2:                     # проверка ФД после сбоя закрытия — нет связи
                    raise KassaError("offline", "Посредник кассы завершился")
            return real(method, set, get)

        f.call = call
        f.fail("FNCloseCheckEx4", close_code, "Нет связи")

    def test_close_unknown_outcome_says_check_tape(self):
        k, f = make()
        self._close_unknown(f, -1)
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "timeout")
        self.assertIn("проверьте ленту", cm.exception.text)
        self.assertNotIn("CancelCheck", f.methods())

    def test_session_params_failure_after_print_is_success(self):
        k, f = make()
        f.fail("FNGetCurrentSessionParams", -1, "Нет связи")
        res = k.sell(receipt())
        self.assertEqual((res.fd, res.shift, res.number), (101, 0, 0))

    def test_reconnect_after_bridge_restart(self):
        k, f = make()
        k.open()
        f.generation += 1                                   # посредник перезапущен: новый объект драйвера
        k.status()
        m = f.methods()
        self.assertEqual(m.count("Connect"), 2)
        self.assertLess(len(m) - 1 - m[::-1].index("Connect"), m.index("GetECRStatus"))
        n = len(f.methods())
        k.status()
        self.assertEqual(f.methods()[n:].count("Connect"), 0)

    def test_no_reconnect_before_open(self):
        k, f = make()
        f.generation += 1
        k.status()
        self.assertNotIn("Connect", f.methods())

    def test_more_offline_codes(self):
        for code in (-16, -17, -18):
            with self.subTest(code=code):
                k, f = make()
                f.fail("GetECRStatus", code, "Порт не открыт")
                with self.assertRaises(KassaError) as cm:
                    k.status()
                self.assertEqual(cm.exception.code, "offline")

    def test_sell_continues_print_first(self):
        k, f = make()
        f.advanced = 3
        k.sell(receipt())
        m = f.methods()
        self.assertLess(m.index("ContinuePrint"), m.index("FNOperation"))

    def test_status_continue_print_failure_is_no_paper(self):
        k, f = make()
        f.advanced = 3
        f.fail("ContinuePrint", 107, "Нет чековой ленты")
        st = k.status()
        self.assertTrue(st.online)
        self.assertFalse(st.paper)

class FailureScenariosTest(unittest.TestCase):
    """Подготовка к тесту на АЗС: сбои настоящей кассы по «Руководству программиста» 5.25 (коды ошибок, режимы)."""

    def test_driver_no_paper_codes(self):
        for code in (107, 108, -34):
            with self.subTest(code=code):
                k, f = make()
                f.fail("GetECRStatus", code, "Нет бумаги")
                with self.assertRaises(KassaError) as cm:
                    k.status()
                self.assertEqual(cm.exception.code, "no_paper")

    def test_busy_printing_retried(self):
        k, f = make()
        f.fail("FNOperation", 80, "Идет печать предыдущей команды", times=2)
        res = k.sell(receipt())
        self.assertEqual(f.methods().count("FNOperation"), 3)
        self.assertEqual(f.sleeps, [0.5, 0.5])
        self.assertEqual(res.fd, 101)

    def test_busy_printing_too_long_not_double(self):
        k, f = make()
        f.fail("FNCloseCheckEx4", 80, "Идет печать предыдущей команды", times=20)
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "offline")
        self.assertIn("занята печатью", cm.exception.text)
        self.assertEqual(f.methods().count("FNCloseCheckEx4"), 7)       # 1 + 6 повторов, не бесконечно
        self.assertIn("CancelCheck", f.methods())                        # ФД не вырос — чек снят, повтор безопасен
        self.assertEqual(f.fd, 100)

    def test_wait_continue_print_then_repeat(self):
        k, f = make()
        f.fail("FNCloseCheckEx4", 88, "Ожидание команды продолжения печати")
        res = k.sell(receipt())
        m = f.methods()
        i = m.index("ContinuePrint")
        self.assertEqual(m[i - 1:i + 2], ["FNCloseCheckEx4", "ContinuePrint", "FNCloseCheckEx4"])
        self.assertEqual((res.fd, f.fd), (101, 101))                     # один чек

    def test_wait_continue_only_once(self):
        k, f = make()
        f.fail("FNOperation", 88, "Ожидание команды продолжения печати", times=5)
        with self.assertRaises(KassaError):
            k.sell(receipt())
        self.assertEqual(f.methods().count("ContinuePrint"), 1)

    def test_fn_shift_over_24h_code_22(self):
        k, f = make()
        f.fail("FNOperation", 22, "Продолжительность смены более 24 часов")
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "shift_24h")
        self.assertNotIn("FNBeginOpenSession", f.methods())

    def test_busy_mode_no_receipt(self):
        for mode in (0, 5, 6, 10, 11, 12, 14):
            with self.subTest(mode=mode):
                k, f = make(mode=mode)
                with self.assertRaises(KassaError) as cm:
                    k.sell(receipt())
                self.assertEqual(cm.exception.code, "bad_receipt")
                self.assertIn(f"режим {mode}", cm.exception.text)
                self.assertNotIn("FNOperation", f.methods())
                self.assertNotIn("FNBeginOpenSession", f.methods())

    def test_close_link_blink_rechecks_fd(self):
        """Обрыв на закрытии, первый запрос ФД тоже без связи, второй — ответ: ФД вырос — чек есть, без повтора."""
        k, f = make()
        real, seen = f.call, {"st": 0}

        def call(method=None, set=None, get=()):
            if method == "FNGetStatus":
                seen["st"] += 1
                if seen["st"] == 2:
                    raise KassaError("offline", "Касса не ответила за 15 с")
            return real(method, set, get)

        f.call = call
        f.fail("FNCloseCheckEx4", -1, "Нет связи", grow_fd=True)
        res = k.sell(receipt())
        self.assertEqual(res.fd, 101)
        self.assertEqual(f.sleeps, [1.0])
        self.assertNotIn("CancelCheck", f.methods())

    def test_close_link_lost_fd_same_cancels_offline(self):
        """Обрыв на закрытии, касса потом ответила, ФД тот же: чека нет — снять и «нет связи» (повтор безопасен)."""
        k, f = make()
        f.fail("FNCloseCheckEx4", -1, "Нет связи")
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "offline")
        self.assertIn("CancelCheck", f.methods())

    def test_operation_offline_no_close(self):
        k, f = make()
        f.fail("FNOperation", -1, "Нет связи")
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "offline")
        self.assertNotIn("FNCloseCheckEx4", f.methods())

    def test_port_busy_on_connect(self):
        k, f = make()
        f.fail("Connect", -3, "COM-порт занят другим приложением")
        with self.assertRaises(KassaError) as cm:
            k.open()
        self.assertEqual((cm.exception.code, cm.exception.text), ("offline", "COM-порт занят другим приложением"))

    def test_bad_baudrate(self):
        k, f = make(baudrate=14400)
        with self.assertRaises(KassaError) as cm:
            k.open()
        self.assertEqual(cm.exception.code, "offline")
        self.assertIn("14400", cm.exception.text)

    def test_cashier_tag_max_64(self):
        k, f = make(cashier_position="старший оператор заправочной станции")
        k.sell(receipt())
        self.assertLessEqual(len(f.set_of("FNSendTag")["TagValueStr"]), 64)

    def test_fn_error_text_shown(self):
        k, f = make()
        f.fail("FNCloseCheckEx4", 235, "ФН: исчерпан ресурс хранения")
        with self.assertRaises(KassaError) as cm:
            k.sell(receipt())
        self.assertEqual(cm.exception.code, "bad_receipt")
        self.assertIn("ресурс", cm.exception.text)
        self.assertIn("CancelCheck", f.methods())


class FuelFlowTest(unittest.TestCase):
    """Чек по факту налива целиком: FuelReceipts → KassaService → PoscenterKassa → поддельный драйвер."""

    def setUp(self):
        from azsfront.controller import Journal
        from azsfront.kassa.journal import ReceiptJournal
        from azsfront.kassa.service import KassaService
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_kassa_fuel import CONFIG
        self.journal = Journal(":memory:")
        self.rj = ReceiptJournal(self.journal)
        self.k, self.f = make()
        self.svc = KassaService(self.k, timeout=5)
        self.svc.start()
        self.assertTrue(self.svc.wait_idle())
        from azsfront.kassa.fuel import FuelReceipts
        self.fr = FuelReceipts(CONFIG, self.rj, self.svc)
        self.events = []
        self.fr.on_event = lambda kind, data: self.events.append((kind, data))

    def tearDown(self):
        self.svc.stop()
        self.journal.close()

    def fill(self):
        row = {"pump": 1, "nozzle": 1, "fuel": "АИ-92", "price": "61.50", "volume": "10.00", "amount": "615.00",
               "prepaid": "615.00", "accepted": "", "payment": "наличные", "base_price": ""}
        with self.journal.lock:
            cur = self.journal.db.execute(
                f"INSERT INTO fills ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
            self.journal.db.commit()
        rid = self.fr.on_fill({**row, "id": cur.lastrowid})
        self.assertTrue(self.svc.wait_idle())
        return rid

    def test_printed(self):
        from azsfront.kassa.journal import PRINTED
        rid = self.fill()
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        self.assertEqual(self.f.fd, 101)

    def test_paper_out_on_close_is_printed_once(self):
        from azsfront.kassa.journal import PRINTED
        self.f.fail("FNCloseCheckEx4", 107, "Нет чековой ленты", grow_fd=True, advanced=2)
        rid = self.fill()
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)    # чек в ФН — «напечатан», не повторять
        self.assertEqual(self.f.fd, 101)
        self.assertEqual(self.f.methods().count("FNCloseCheckEx4"), 1)

    def test_paper_out_on_line_then_retry_one_check(self):
        from azsfront.kassa.journal import ERROR, PRINTED
        self.f.fail("FNOperation", 107, "Нет чековой ленты")
        rid = self.fill()
        r = self.rj.get(rid)
        self.assertEqual((r["state"], r["error_code"]), (ERROR, "no_paper"))
        self.assertEqual(self.f.fd, 100)
        self.fr.print_receipt(rid)
        self.assertTrue(self.svc.wait_idle())
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        self.assertEqual(self.f.fd, 101)

    def test_closed_shift_opens_and_prints(self):
        from azsfront.kassa.journal import PRINTED
        self.f.mode = 4
        rid = self.fill()
        self.assertEqual(self.rj.get(rid)["state"], PRINTED)
        self.assertIn("FNOpenSession", self.f.methods())

    def test_unknown_outcome_asks_to_check_tape(self):
        from azsfront.kassa.journal import ERROR
        real = self.f.call
        dead = {"on": False}

        def call(method=None, set=None, get=()):
            if dead["on"]:
                raise KassaError("offline", "Посредник кассы завершился")
            if method == "FNCloseCheckEx4":
                dead["on"] = True                               # обрыв USB прямо на закрытии чека
                raise KassaError("offline", "Касса не ответила за 15 с")
            return real(method, set, get)

        self.f.call = call
        rid = self.fill()
        r = self.rj.get(rid)
        self.assertEqual((r["state"], r["error_code"]), (ERROR, "timeout"))
        self.assertIn("проверьте ленту", r["error_text"])
        self.assertNotIn("CancelCheck", self.f.methods())


if __name__ == "__main__":
    unittest.main()
