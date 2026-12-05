"""Драйвер кассы АТОЛ 10 (Драйвер ККТ 10, `fptr10.dll`): чек и смена — JSON-заданиями (`processJson`).

Задания: `sell`, `openShift`, `closeShift`, `reportX`, `cashIn`, `cashOutcome`, `getDeviceStatus`, `getShiftStatus`.
Python-обёртка `libfptr10.py` входит в дистрибутив драйвера и в репозиторий не кладётся: скопируйте её из папки
`wrappers/python` дистрибутива в `azsfront/kassa/` (или сделайте доступной через `PYTHONPATH`).
Библиотека 64-битная, как и программа, посредник не нужен. В тестах вместо `IFptr` подставляется поддельный объект с теми же
методами (`fptr=`)."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Callable

from ..protocols.common import money
from .base import Kassa
try:                                   # обёртка драйвера ККТ 10 — из дистрибутива АТОЛ, в репозиторий не входит
    from .libfptr10 import IFptr
except ImportError:
    try:
        from libfptr10 import IFptr
    except ImportError:
        IFptr = None
from .model import KassaError, KassaStatus, Receipt, ReceiptKind, ReceiptResult

SNO_TYPES = {"ОСН": "osn", "УСН доход": "usnIncome", "УСН доход − расход": "usnIncomeOutcome", "ЕСХН": "esn", "ПСН": "patent"}
SUBJECT_TYPES = {"товар": "commodity", "подакцизный товар": "excise", "работа": "job", "услуга": "service",
                 "иной предмет расчёта": "13"}
PAY_METHODS = {4: "fullPayment", 3: "advance"}         # тег 1214 -> имя в задании
DEFAULT_TAX_TYPES = {"1": "vat22", "2": "vat10", "3": "vat0", "4": "none", "5": "vat122", "6": "vat110"}
DEFAULTS = {"connection": "com", "com_port": 1, "baudrate": 115200, "ip": "", "tcp_port": 5555, "model": 500,
            "library_path": "", "tax_types": DEFAULT_TAX_TYPES}
UNKNOWN_TEXT = "Касса не подтвердила чек — проверьте ленту кассы, прежде чем повторять"
OFFLINE_NAMES = ("NO_CONNECTION", "PORT_BUSY", "PORT_NOT_AVAILABLE", "CONNECTION_LOST", "NO_CONNECTION_WITH_SERVER")
SHIFT_CLOSED_NAMES = ("DENIED_IN_CLOSED_SHIFT",)


def _codes(names: tuple[str, ...]) -> set[int]:
    if IFptr is None:
        return set()
    return {getattr(IFptr, f"LIBFPTR_ERROR_{n}") for n in names if hasattr(IFptr, f"LIBFPTR_ERROR_{n}")}


def kassa_error(code: int, text: str) -> KassaError:
    """Код ошибки драйвера -> ошибка ядра."""
    if code in _codes(OFFLINE_NAMES):
        return KassaError("offline", text or "Нет связи с кассой")
    if code in _codes(("NO_PAPER",)):
        return KassaError("no_paper")
    if code in _codes(("SHIFT_EXPIRED",)):
        return KassaError("shift_24h")
    return KassaError("bad_receipt", f"{text} (код {code})" if text else f"Ошибка кассы, код {code}")


class ShiftClosed(KassaError):
    """Команда отклонена: смена не открыта."""


class AtolKassa(Kassa):
    def __init__(self, params: dict, fptr: Callable[[], object] | None = None,
                 now: Callable[[], datetime] = datetime.now):
        self.p = {**DEFAULTS, **(params or {})}
        self._factory = fptr if fptr is not None else self._real_fptr
        self.now = now
        self.f = None

    def _real_fptr(self):
        if IFptr is None:
            raise KassaError("offline", "Нет обёртки libfptr10.py: скопируйте её из дистрибутива драйвера ККТ 10 в azsfront/kassa/")
        return IFptr(str(self.p["library_path"]))

    # ---------- связь ----------

    def _settings(self) -> dict:
        p = self.p
        s = {IFptr.LIBFPTR_SETTING_MODEL: int(p["model"])}
        if p["connection"] == "tcp":
            s.update({IFptr.LIBFPTR_SETTING_PORT: IFptr.LIBFPTR_PORT_TCPIP, IFptr.LIBFPTR_SETTING_IPADDRESS: str(p["ip"]),
                      IFptr.LIBFPTR_SETTING_IPPORT: int(p["tcp_port"])})
        elif p["connection"] == "usb":
            s[IFptr.LIBFPTR_SETTING_PORT] = IFptr.LIBFPTR_PORT_USB
        else:
            s.update({IFptr.LIBFPTR_SETTING_PORT: IFptr.LIBFPTR_PORT_COM,
                      IFptr.LIBFPTR_SETTING_COM_FILE: f"COM{int(p['com_port'])}",
                      IFptr.LIBFPTR_SETTING_BAUDRATE: int(p["baudrate"])})
        return s

    def open(self) -> None:
        if self.f is None:
            try:
                self.f = self._factory()
            except Exception as e:                      # нет драйвера: fptr10.dll не найдена, не та разрядность
                raise KassaError("offline", f"Драйвер АТОЛ 10 не загружен: {e}") from e
        self.f.setSettings(self._settings())
        if self.f.open() < 0 or not self.f.isOpened():
            raise self._error()

    def close(self) -> None:
        f, self.f = self.f, None
        if f is not None:
            try:
                f.close()
            except Exception:
                pass

    def _error(self) -> KassaError:
        return kassa_error(self.f.errorCode(), self.f.errorDescription())

    def _job(self, task: dict) -> dict:
        """JSON-задание -> ответ (словарь); ошибка драйвера — `KassaError`."""
        if self.f is None:
            raise KassaError("offline", "Касса не подключена")
        self.f.setParam(IFptr.LIBFPTR_PARAM_JSON_DATA, json.dumps(task, ensure_ascii=False))
        rc = self.f.processJson()
        try:
            answer = json.loads(self.f.getParamString(IFptr.LIBFPTR_PARAM_JSON_DATA) or "{}")
        except ValueError:
            answer = {}
        if rc < 0:
            e = self._error()
            if self.f.errorCode() in _codes(SHIFT_CLOSED_NAMES):
                raise ShiftClosed("bad_receipt", e.text)
            raise e
        return answer

    # ---------- состояние ----------

    def status(self) -> KassaStatus:
        dev = self._job({"type": "getDeviceStatus"}).get("deviceStatus") or {}
        shift = self._job({"type": "getShiftStatus"}).get("shiftStatus") or {}
        info = (self._job({"type": "getDeviceInfo"}).get("deviceInfo")) or {}
        state = dev.get("shift") or shift.get("state") or "closed"
        return KassaStatus(True, shift_open=state in ("opened", "expired"), shift_no=int(shift.get("number") or 0),
                           shift_hours=24.0 if state == "expired" else 0.0, receipts_in_shift=self._receipts(state),
                           cash=self._cash(), paper=bool(dev.get("paperPresent", True)),
                           fn_full=bool(dev.get("fnFiscal") is False and dev.get("fnPresent")),
                           model=str(info.get("modelName") or "АТОЛ"), serial=str(info.get("serial") or ""))

    def _receipts(self, state: str) -> int:
        if state == "closed":
            return 0
        try:
            self.f.setParam(IFptr.LIBFPTR_PARAM_FN_DATA_TYPE, IFptr.LIBFPTR_FNDT_SHIFT)
            return int(self.f.getParamInt(IFptr.LIBFPTR_PARAM_RECEIPT_NUMBER)) if self.f.fnQueryData() == 0 else 0
        except Exception:
            return 0

    def _cash(self) -> Decimal:
        try:
            self.f.setParam(IFptr.LIBFPTR_PARAM_DATA_TYPE, IFptr.LIBFPTR_DT_CASH_SUM)
            if self.f.queryData() < 0:
                return Decimal(0)
            return Decimal(str(self.f.getParamDouble(IFptr.LIBFPTR_PARAM_SUM))).quantize(Decimal("0.01"))
        except Exception:
            return Decimal(0)

    # ---------- документы ----------

    @staticmethod
    def _operator(cashier: str, inn: str) -> dict:
        op = {"name": cashier}
        if inn:
            op["vatin"] = inn
        return {"operator": op}

    def _result(self, title: str, answer: dict) -> ReceiptResult:
        fp = answer.get("fiscalParams") or {}
        fd = int(fp.get("fiscalDocumentNumber") or 0)
        shift = int(fp.get("shiftNumber") or 0)
        text = f"{title}\nСМЕНА {shift}" + (f"  ФД {fd}" if fd else "")
        return ReceiptResult(fd, str(fp.get("fiscalDocumentSign") or ""), shift, int(fp.get("fiscalReceiptNumber") or 0),
                             self.now().isoformat(timespec="seconds"), text)

    def open_shift(self, cashier: str, inn: str) -> ReceiptResult:
        return self._result("ОТЧЁТ ОБ ОТКРЫТИИ СМЕНЫ", self._job({"type": "openShift", **self._operator(cashier, inn)}))

    def close_shift(self, cashier: str, inn: str) -> ReceiptResult:
        return self._result("ОТЧЁТ О ЗАКРЫТИИ СМЕНЫ (Z)",
                            self._job({"type": "closeShift", **self._operator(cashier, inn)}))

    def report_x(self, cashier: str, inn: str) -> ReceiptResult:
        return self._result("X-ОТЧЁТ", self._job({"type": "reportX", **self._operator(cashier, inn)}))

    def _cash_job(self, kind: str, title: str, amount: Decimal, cashier: str, inn: str) -> ReceiptResult:
        task = {"type": kind, "cashSum": float(Decimal(amount)), **self._operator(cashier, inn)}
        try:
            answer = self._job(task)
        except ShiftClosed:                             # смена не открыта: открыть и повторить один раз
            self.open_shift(cashier, inn)
            answer = self._job(task)
        return self._result(f"{title} {money(Decimal(amount))}", answer)

    def cash_in(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult:
        return self._cash_job("cashIn", "ВНЕСЕНИЕ", amount, cashier, inn)

    def cash_out(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult:
        return self._cash_job("cashOut", "ВЫПЛАТА", amount, cashier, inn)

    def cancel_receipt(self) -> None:
        if self.f is None or self.f.cancelReceipt() < 0:
            code = self.f.errorCode() if self.f is not None else 0
            if self.f is None or code not in _codes(("NO_RECEIPT_OPENED", "RECEIPT_NOT_OPENED")):
                raise self._error() if self.f is not None else KassaError("offline", "Касса не подключена")

    # ---------- чек ----------

    def _task(self, receipt: Receipt) -> dict:
        if receipt.sno not in SNO_TYPES:
            raise KassaError("bad_receipt", f"Система налогообложения «{receipt.sno}» не поддерживается кассой")
        taxes = {str(k): v for k, v in {**DEFAULT_TAX_TYPES, **(self.p.get("tax_types") or {})}.items()}
        items = []
        for ln in receipt.lines:
            if ln.subject not in SUBJECT_TYPES:
                raise KassaError("bad_receipt", f"«{ln.name}»: признак предмета расчёта «{ln.subject}» не известен")
            tax = taxes.get(str(ln.tax_group))
            if tax is None:
                raise KassaError("bad_receipt", f"«{ln.name}»: нет ставки НДС для налоговой группы {ln.tax_group}")
            item = {"type": "position", "name": ln.name, "price": float(ln.price), "quantity": float(ln.qty),
                    "amount": float(ln.amount), "measurementUnit": "liter" if ln.unit == "л" else "piece",
                    "paymentMethod": PAY_METHODS[ln.pay_method.tag], "paymentObject": SUBJECT_TYPES[ln.subject],
                    "tax": {"type": tax}}
            if ln.section is not None:
                item["department"] = int(ln.section)
            if ln.discount > 0:
                item["infoDiscountAmount"] = float(ln.discount)
            items.append(item)
        payments = [{"type": "cash" if p.kind == "cash" else "electronically", "sum": float(p.amount)}
                    for p in receipt.payments if p.amount > 0]
        return {"type": "sell", "taxationType": SNO_TYPES[receipt.sno], **self._operator(receipt.cashier, receipt.cashier_inn),
                "items": items, "payments": payments}

    def _closed_document(self) -> dict | None:
        """После сбоя: чек уже закрыт в ФН? Да — его фискальные реквизиты (и допечатать, если не допечатан), нет — None."""
        try:
            self.f.checkDocumentClosed()
            if not self.f.getParamBool(IFptr.LIBFPTR_PARAM_DOCUMENT_CLOSED):
                return None
            if not self.f.getParamBool(IFptr.LIBFPTR_PARAM_DOCUMENT_PRINTED):
                self.f.continuePrint()
            self.f.setParam(IFptr.LIBFPTR_PARAM_FN_DATA_TYPE, IFptr.LIBFPTR_FNDT_LAST_RECEIPT)
            if self.f.fnQueryData() < 0:
                return {}
            return {"fiscalParams": {"fiscalDocumentNumber": self.f.getParamInt(IFptr.LIBFPTR_PARAM_DOCUMENT_NUMBER),
                                     "fiscalDocumentSign": self.f.getParamString(IFptr.LIBFPTR_PARAM_FISCAL_SIGN)}}
        except Exception:
            raise KassaError("timeout", UNKNOWN_TEXT)

    def sell(self, receipt: Receipt) -> ReceiptResult:
        if receipt.kind != ReceiptKind.SELL:
            raise KassaError("not_supported", "Касса АТОЛ в этом шаге печатает только чеки прихода")
        task = self._task(receipt)
        try:
            answer = self._job(task)
        except ShiftClosed:                             # смена не открыта — открыть и повторить один раз
            self.open_shift(receipt.cashier, receipt.cashier_inn)
            answer = self._job(task)
        except KassaError as e:
            if e.code == "offline":                     # связь пропала на закрытии: исход неизвестен
                raise KassaError("timeout", UNKNOWN_TEXT) from e
            closed = self._closed_document()
            if closed is None:                          # чек в ФН не закрыт — снять открытый
                try:
                    self.cancel_receipt()
                except KassaError:
                    pass
                raise
            answer = closed                             # чек закрыт в ФН: не повторять
        return self._receipt_result(receipt, answer)

    def _receipt_result(self, receipt: Receipt, answer: dict) -> ReceiptResult:
        fp = answer.get("fiscalParams") or {}
        fd, sign = int(fp.get("fiscalDocumentNumber") or 0), str(fp.get("fiscalDocumentSign") or "")
        shift, number = int(fp.get("shiftNumber") or 0), int(fp.get("fiscalReceiptNumber") or 0)
        cash = sum((p.amount for p in receipt.payments if p.kind == "cash"), Decimal(0))
        cashless = sum((p.amount for p in receipt.payments if p.kind != "cash"), Decimal(0))
        lines = ["КАССОВЫЙ ЧЕК / ПРИХОД (АТОЛ)"]
        for ln in receipt.lines:
            lines += [ln.name, f"  {ln.price} × {ln.qty} {ln.unit}", f"  = {money(ln.amount)}"]
        lines.append(f"ИТОГ {money(receipt.total)}")
        if cash:
            lines.append(f"НАЛИЧНЫМИ {money(cash)}")
        if cashless:
            lines.append(f"БЕЗНАЛИЧНЫМИ {money(cashless)}")
        if receipt.change > 0:
            lines.append(f"СДАЧА {receipt.change}")
        lines += [f"Кассир {receipt.cashier}" + (f" ИНН {receipt.cashier_inn}" if receipt.cashier_inn else ""),
                  f"СМЕНА {shift}  ЧЕК {number}", f"ФД {fd}  ФП {sign}"]
        return ReceiptResult(fd, sign, shift, number, self.now().isoformat(timespec="seconds"), "\n".join(lines))
