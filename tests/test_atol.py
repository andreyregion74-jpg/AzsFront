"""Драйвер кассы АТОЛ 10 на поддельной библиотеке `IFptr`: задания JSON, состояние, ошибки, чек, закрытый после сбоя."""

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from azsfront.kassa.atol import AtolKassa, DEFAULT_TAX_TYPES, kassa_error  # noqa: E402
from azsfront.kassa.base import DRIVER_NAMES, make_kassa  # noqa: E402
from azsfront.kassa.atol import IFptr  # noqa: E402

if IFptr is None:
    raise unittest.SkipTest("нет libfptr10.py из дистрибутива драйвера ККТ 10")
from azsfront.kassa.model import KassaError, Payment, Receipt, ReceiptKind, ReceiptLine  # noqa: E402

D = Decimal
P = IFptr
SHIFT_CLOSED = P.LIBFPTR_ERROR_DENIED_IN_CLOSED_SHIFT


class FakeFptr:
    """Поддельный `IFptr`: заданные ответы на задания, ошибки по типу задания, журнал вызовов."""

    def __init__(self):
        self.settings: dict = {}
        self.opened = False
        self.jobs: list[dict] = []
        self.answers: dict[str, dict] = {}
        self.errors: dict[str, list[tuple[int, str]]] = {}      # тип задания -> очередь ошибок
        self.params: dict = {}
        self.code, self.text = 0, ""
        self.open_result = 0
        self.calls: list[str] = []
        self.closed_doc, self.printed = False, True

    def setSettings(self, s):
        self.settings = s

    def open(self):
        self.calls.append("open")
        self.opened = self.open_result >= 0
        if self.open_result < 0:
            self.code, self.text = P.LIBFPTR_ERROR_NO_CONNECTION, "Нет связи"
        return self.open_result

    def isOpened(self):
        return self.opened

    def close(self):
        self.opened = False

    def errorCode(self):
        return self.code

    def errorDescription(self):
        return self.text

    def setParam(self, pid, value):
        self.params[pid] = value

    def getParamString(self, pid):
        return self.params.get(("out", pid), "")

    def getParamInt(self, pid):
        return self.params.get(("out", pid), 0)

    def getParamDouble(self, pid):
        return self.params.get(("out", pid), 0.0)

    def getParamBool(self, pid):
        return {P.LIBFPTR_PARAM_DOCUMENT_CLOSED: self.closed_doc,
                P.LIBFPTR_PARAM_DOCUMENT_PRINTED: self.printed}.get(pid, False)

    def processJson(self):
        task = json.loads(self.params[P.LIBFPTR_PARAM_JSON_DATA])
        self.jobs.append(task)
        queue = self.errors.get(task["type"])
        if queue:
            self.code, self.text = queue.pop(0)
            return -1
        self.code = 0
        self.params[("out", P.LIBFPTR_PARAM_JSON_DATA)] = json.dumps(self.answers.get(task["type"], {}))
        return 0

    def queryData(self):
        self.params[("out", P.LIBFPTR_PARAM_SUM)] = 1234.5
        return 0

    def fnQueryData(self):
        dt = self.params.get(P.LIBFPTR_PARAM_FN_DATA_TYPE)
        if dt == P.LIBFPTR_FNDT_SHIFT:
            self.params[("out", P.LIBFPTR_PARAM_RECEIPT_NUMBER)] = 7
        elif dt == P.LIBFPTR_FNDT_LAST_RECEIPT:
            self.params[("out", P.LIBFPTR_PARAM_DOCUMENT_NUMBER)] = 55
            self.params[("out", P.LIBFPTR_PARAM_FISCAL_SIGN)] = "123456"
        return 0

    def checkDocumentClosed(self):
        self.calls.append("checkDocumentClosed")
        return 0

    def continuePrint(self):
        self.calls.append("continuePrint")
        return 0

    def cancelReceipt(self):
        self.calls.append("cancelReceipt")
        return 0


def make(**params):
    f = FakeFptr()
    k = AtolKassa({"com_port": 7, **params}, fptr=lambda: f)
    return k, f


def receipt(**kw) -> Receipt:
    line = ReceiptLine("АИ-92", D("50.00"), D("10"), D("500.00"), 1, "товар", 1)
    base = dict(kind=ReceiptKind.SELL, sno="ОСН", cashier="Иванов И. И.", cashier_inn="123456789012", lines=[line],
                payments=[Payment("cash", D("500.00"))])
    base.update(kw)
    return Receipt(**base)


class ConnectTest(unittest.TestCase):
    def test_open_com(self):
        k, f = make(baudrate=57600)
        k.open()
        self.assertEqual(f.settings, {P.LIBFPTR_SETTING_MODEL: 500, P.LIBFPTR_SETTING_PORT: P.LIBFPTR_PORT_COM,
                                      P.LIBFPTR_SETTING_COM_FILE: "COM7", P.LIBFPTR_SETTING_BAUDRATE: 57600})

    def test_open_tcp(self):
        k, f = make(connection="tcp", ip="192.168.1.5", tcp_port=5555)
        k.open()
        self.assertEqual(f.settings[P.LIBFPTR_SETTING_PORT], P.LIBFPTR_PORT_TCPIP)
        self.assertEqual(f.settings[P.LIBFPTR_SETTING_IPADDRESS], "192.168.1.5")
        self.assertNotIn(P.LIBFPTR_SETTING_COM_FILE, f.settings)

    def test_open_fails_offline(self):
        k, f = make()
        f.open_result = -1
        with self.assertRaises(KassaError) as cm:
            k.open()
        self.assertEqual(cm.exception.code, "offline")

    def test_no_driver_is_offline(self):
        def boom():
            raise OSError("fptr10.dll")
        with self.assertRaises(KassaError) as cm:
            AtolKassa({}, fptr=boom).open()
        self.assertEqual(cm.exception.code, "offline")

    def test_close_is_idempotent(self):
        k, f = make()
        k.open()
        k.close()
        k.close()
        self.assertFalse(f.opened)


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.k, self.f = make()
        self.k.open()
        self.f.answers = {"getDeviceStatus": {"deviceStatus": {"shift": "opened", "paperPresent": True,
                                                               "fnPresent": True, "fnFiscal": True}},
                          "getShiftStatus": {"shiftStatus": {"number": 12, "state": "opened"}},
                          "getDeviceInfo": {"deviceInfo": {"modelName": "АТОЛ 30Ф", "serial": "0123"}}}

    def test_open_shift(self):
        s = self.k.status()
        self.assertEqual((s.online, s.shift_open, s.shift_no, s.receipts_in_shift, s.paper), (True, True, 12, 7, True))
        self.assertEqual((s.model, s.serial, s.cash), ("АТОЛ 30Ф", "0123", D("1234.50")))
        self.assertFalse(s.shift_over_24h)

    def test_expired_shift(self):
        self.f.answers["getDeviceStatus"]["deviceStatus"]["shift"] = "expired"
        s = self.k.status()
        self.assertTrue(s.shift_open and s.shift_over_24h)

    def test_closed_shift(self):
        self.f.answers["getDeviceStatus"]["deviceStatus"]["shift"] = "closed"
        s = self.k.status()
        self.assertEqual((s.shift_open, s.receipts_in_shift), (False, 0))

    def test_no_paper(self):
        self.f.answers["getDeviceStatus"]["deviceStatus"]["paperPresent"] = False
        self.assertFalse(self.k.status().paper)


class ErrorsTest(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(kassa_error(P.LIBFPTR_ERROR_NO_CONNECTION, "").code, "offline")
        self.assertEqual(kassa_error(P.LIBFPTR_ERROR_PORT_BUSY, "").code, "offline")
        self.assertEqual(kassa_error(P.LIBFPTR_ERROR_NO_PAPER, "").code, "no_paper")
        self.assertEqual(kassa_error(P.LIBFPTR_ERROR_SHIFT_EXPIRED, "").code, "shift_24h")
        e = kassa_error(9999, "что-то")
        self.assertEqual(e.code, "bad_receipt")
        self.assertIn("9999", e.text)

    def test_job_error(self):
        k, f = make()
        k.open()
        f.errors["reportX"] = [(P.LIBFPTR_ERROR_NO_PAPER, "нет бумаги")]
        with self.assertRaises(KassaError) as cm:
            k.report_x("К", "")
        self.assertEqual(cm.exception.code, "no_paper")


class ShiftTest(unittest.TestCase):
    def setUp(self):
        self.k, self.f = make()
        self.k.open()

    def test_open_close_x(self):
        self.f.answers["openShift"] = {"fiscalParams": {"fiscalDocumentNumber": 10, "shiftNumber": 5}}
        r = self.k.open_shift("Иванов", "1234")
        self.assertEqual((r.fd, r.shift), (10, 5))
        self.assertEqual(self.f.jobs[-1], {"type": "openShift", "operator": {"name": "Иванов", "vatin": "1234"}})
        self.k.close_shift("Иванов", "")
        self.assertEqual(self.f.jobs[-1], {"type": "closeShift", "operator": {"name": "Иванов"}})
        self.k.report_x("Иванов", "")
        self.assertEqual(self.f.jobs[-1]["type"], "reportX")

    def test_cash_in_out(self):
        self.k.cash_in(D("100.50"), "К", "")
        self.assertEqual(self.f.jobs[-1], {"type": "cashIn", "cashSum": 100.5, "operator": {"name": "К"}})
        self.k.cash_out(D("20"), "К", "")
        self.assertEqual((self.f.jobs[-1]["type"], self.f.jobs[-1]["cashSum"]), ("cashOut", 20.0))

    def test_cash_opens_closed_shift_once(self):
        self.f.errors["cashIn"] = [(SHIFT_CLOSED, "смена закрыта")]
        self.k.cash_in(D("10"), "К", "")
        self.assertEqual([j["type"] for j in self.f.jobs], ["cashIn", "openShift", "cashIn"])

    def test_cash_closed_shift_twice_fails(self):
        self.f.errors["cashIn"] = [(SHIFT_CLOSED, "смена закрыта")] * 2
        with self.assertRaises(KassaError):
            self.k.cash_in(D("10"), "К", "")


class SellTest(unittest.TestCase):
    def setUp(self):
        self.k, self.f = make()
        self.k.open()
        self.f.answers["sell"] = {"fiscalParams": {"fiscalDocumentNumber": 77, "fiscalDocumentSign": "999",
                                                   "shiftNumber": 3, "fiscalReceiptNumber": 8}}

    def test_job(self):
        r = self.k.sell(receipt())
        task = self.f.jobs[-1]
        self.assertEqual(task["type"], "sell")
        self.assertEqual(task["taxationType"], "osn")
        self.assertEqual(task["operator"], {"name": "Иванов И. И.", "vatin": "123456789012"})
        self.assertEqual(task["payments"], [{"type": "cash", "sum": 500.0}])
        item = task["items"][0]
        self.assertEqual((item["name"], item["price"], item["quantity"], item["amount"]), ("АИ-92", 50.0, 10.0, 500.0))
        self.assertEqual((item["measurementUnit"], item["paymentMethod"], item["paymentObject"], item["department"]),
                         ("liter", "fullPayment", "commodity", 1))
        self.assertEqual(item["tax"], {"type": DEFAULT_TAX_TYPES["1"]})
        self.assertNotIn("infoDiscountAmount", item)
        self.assertEqual((r.fd, r.fp, r.shift, r.number), (77, "999", 3, 8))
        self.assertIn("ФД 77  ФП 999", r.text)

    def test_discount_and_cashless(self):
        line = ReceiptLine("АИ-92", D("50.00"), D("10"), D("490.00"), 1, "товар", 1)
        self.k.sell(receipt(lines=[line], payments=[Payment("cash", D("100")), Payment("cashless", D("390"))]))
        task = self.f.jobs[-1]
        self.assertEqual(task["items"][0]["infoDiscountAmount"], 10.0)
        self.assertEqual([p["type"] for p in task["payments"]], ["cash", "electronically"])

    def test_tax_types_from_params(self):
        k, f = make(tax_types={"1": "vat20"})
        k.open()
        k.sell(receipt())
        self.assertEqual(f.jobs[-1]["items"][0]["tax"], {"type": "vat20"})

    def test_unknown_tax_group(self):
        line = ReceiptLine("АИ-92", D("50.00"), D("10"), D("500.00"), 9, "товар", 1)
        with self.assertRaises(KassaError) as cm:
            self.k.sell(receipt(lines=[line]))
        self.assertEqual(cm.exception.code, "bad_receipt")
        self.assertEqual(self.f.jobs, [])

    def test_bad_sno_and_subject(self):
        with self.assertRaises(KassaError):
            self.k.sell(receipt(sno="неизвестная"))
        line = ReceiptLine("АИ-92", D("50.00"), D("10"), D("500.00"), 1, "что-то", 1)
        with self.assertRaises(KassaError):
            self.k.sell(receipt(lines=[line]))

    def test_only_sell(self):
        with self.assertRaises(KassaError) as cm:
            self.k.sell(receipt(kind=ReceiptKind.SELL_RETURN))
        self.assertEqual(cm.exception.code, "not_supported")

    def test_shift_closed_opens_and_retries(self):
        self.f.errors["sell"] = [(SHIFT_CLOSED, "смена закрыта")]
        r = self.k.sell(receipt())
        self.assertEqual([j["type"] for j in self.f.jobs], ["sell", "openShift", "sell"])
        self.assertEqual(r.fd, 77)

    def test_failure_not_closed_cancels(self):
        self.f.errors["sell"] = [(P.LIBFPTR_ERROR_NO_PAPER, "нет бумаги")]
        with self.assertRaises(KassaError) as cm:
            self.k.sell(receipt())
        self.assertEqual(cm.exception.code, "no_paper")
        self.assertIn("cancelReceipt", self.f.calls)

    def test_failure_but_closed_in_fn(self):
        self.f.errors["sell"] = [(P.LIBFPTR_ERROR_NO_PAPER, "нет бумаги")]
        self.f.closed_doc, self.f.printed = True, False
        r = self.k.sell(receipt())
        self.assertEqual((r.fd, r.fp), (55, "123456"))
        self.assertIn("continuePrint", self.f.calls)
        self.assertNotIn("cancelReceipt", self.f.calls)

    def test_offline_on_close_is_unknown(self):
        self.f.errors["sell"] = [(P.LIBFPTR_ERROR_CONNECTION_LOST, "связь потеряна")]
        with self.assertRaises(KassaError) as cm:
            self.k.sell(receipt())
        self.assertEqual(cm.exception.code, "timeout")
        self.assertNotIn("cancelReceipt", self.f.calls)


class MakeTest(unittest.TestCase):
    def test_make_kassa(self):
        k = make_kassa({"driver": "atol", "atol": {"com_port": 3}, "legal_entity": 1})
        self.assertIsInstance(k, AtolKassa)
        self.assertEqual(k.p["com_port"], 3)
        self.assertIsNone(k.f)                       # драйвер не загружается до open()

    def test_driver_name(self):
        self.assertEqual(DRIVER_NAMES["atol"], "АТОЛ 10")


if __name__ == "__main__":
    unittest.main()
