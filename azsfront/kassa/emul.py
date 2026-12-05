"""Эмулятор ККТ для стенда и тестов: смена, счётчики ФН, номера чеков, наличные в кассе, текст чеков.

Состояние — в `state_file` (JSON) и переживает перезапуск, как стенд колонок. Режимы отказа: `fail_next(code)`,
`fail_mode(code)` или файл команд (`fail no_paper` / `fail offline` / … / `ok`; файл очищается после чтения)."""

from __future__ import annotations

import json
import random
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Callable

from ..protocols.common import money
from .base import Kassa
from .model import ERROR_TEXTS, KassaError, KassaStatus, Receipt, ReceiptKind, ReceiptResult

MODEL = "Эмулятор ККТ"


def _m(x: Decimal) -> str:
    return str(money(x))


EMUL_INDICATOR = "Касса (ЭМУЛЯТОР)"
EMUL_WARNING = "Касса — эмулятор: чеки не фискальные, в налоговую и ОФД не уходят"


def is_emulator(kassa) -> bool:
    """Эмулятор ККТ — драйвер или служба кассы, за которой он стоит."""
    return isinstance(getattr(kassa, "kassa", kassa), EmulKassa)


class EmulKassa(Kassa):
    def __init__(self, state_file: str | None = None, receipts_file: str | None = None,
                 commands_file: str | None = None, now: Callable[[], datetime] = datetime.now):
        self.state_file = Path(state_file) if state_file else None
        self.receipts_file = Path(receipts_file) if receipts_file else None
        self.commands_file = Path(commands_file) if commands_file else None
        self.now = now
        self.printed: list[str] = []
        self._next: str | None = None
        self._mode: str | None = None
        self.st = {"shift_open": False, "shift_no": 0, "opened_at": "", "number": 0, "fd": 0, "cash": "0",
                   "income": "0"}

    # ---------- режимы отказа ----------

    def fail_next(self, code: str) -> None:
        self._next = code

    def fail_mode(self, code: str | None) -> None:
        self._mode = code

    def _begin(self) -> None:
        if self.commands_file is not None and self.commands_file.exists():
            for line in self.commands_file.read_text(encoding="utf-8").splitlines():
                words = line.split()
                if words[:1] == ["ok"]:
                    self._mode = None
                elif words[:1] == ["fail"] and len(words) > 1 and words[1] in ERROR_TEXTS:
                    self._mode = words[1]
            self.commands_file.write_text("", encoding="utf-8")
        code, self._next = self._next, None
        code = code or self._mode
        if code:
            raise KassaError(code)

    # ---------- состояние ----------

    def open(self) -> None:
        if self.state_file is not None and self.state_file.exists():
            self.st.update(json.loads(self.state_file.read_text(encoding="utf-8")))

    def close(self) -> None:
        self._save()

    def _save(self) -> None:
        if self.state_file is not None:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(self.st, ensure_ascii=False), encoding="utf-8")

    def _hours(self) -> float:
        if not self.st["shift_open"] or not self.st["opened_at"]:
            return 0.0
        return (self.now() - datetime.fromisoformat(self.st["opened_at"])).total_seconds() / 3600

    def status(self) -> KassaStatus:
        self._begin()
        return KassaStatus(True, self.st["shift_open"], self.st["shift_no"], self.st["opened_at"], self._hours(),
                           self.st["number"], Decimal(self.st["cash"]), model=MODEL, serial="0000000001")

    # ---------- документы ----------

    def _doc(self, title: str, body: list[str], cashier: str, inn: str) -> ReceiptResult:
        self.st["fd"] += 1
        fp = "".join(random.choice("0123456789") for _ in range(10))
        at = self.now().isoformat(timespec="seconds")
        lines = [title, *body, f"Кассир {cashier}" + (f" ИНН {inn}" if inn else ""),
                 f"СМЕНА {self.st['shift_no']}  ЧЕК {self.st['number']}", f"ФД {self.st['fd']}  ФП {fp}",
                 at.replace("T", " "), "-" * 32]
        text = "\n".join(lines)
        self.printed.append(text)
        if self.receipts_file is not None:
            self.receipts_file.parent.mkdir(parents=True, exist_ok=True)
            with self.receipts_file.open("a", encoding="utf-8") as f:
                f.write(text + "\n")
        self._save()
        return ReceiptResult(self.st["fd"], fp, self.st["shift_no"], self.st["number"], at, text)

    def _ensure_shift(self, cashier: str, inn: str) -> None:
        if not self.st["shift_open"]:
            self._open_shift(cashier, inn)
        elif self._hours() >= 24:
            raise KassaError("shift_24h")

    def _open_shift(self, cashier: str, inn: str) -> ReceiptResult:
        self.st.update(shift_open=True, shift_no=self.st["shift_no"] + 1, number=0, income="0",
                       opened_at=self.now().isoformat(timespec="seconds"))
        return self._doc("ОТЧЁТ ОБ ОТКРЫТИИ СМЕНЫ", [], cashier, inn)

    def open_shift(self, cashier: str, inn: str) -> ReceiptResult:
        self._begin()
        if self.st["shift_open"]:
            raise KassaError("bad_receipt", "Смена на кассе уже открыта")
        return self._open_shift(cashier, inn)

    def _report(self, title: str) -> list[str]:
        return [title, f"ЧЕКОВ ПРИХОДА {self.st['number']}", f"ПРИХОД {_m(Decimal(self.st['income']))}",
                f"НАЛИЧНЫХ В КАССЕ {_m(Decimal(self.st['cash']))}"]

    def close_shift(self, cashier: str, inn: str) -> ReceiptResult:
        self._begin()
        if not self.st["shift_open"]:
            raise KassaError("bad_receipt", "Смена на кассе закрыта")
        body = self._report("Z-ОТЧЁТ")
        res = self._doc("ОТЧЁТ О ЗАКРЫТИИ СМЕНЫ", body, cashier, inn)
        self.st.update(shift_open=False, number=0, income="0", opened_at="")
        self._save()
        return res

    def report_x(self, cashier: str, inn: str) -> ReceiptResult:
        self._begin()
        self.st["fd"] -= 1                      # X-отчёт — не фискальный документ, номер ФД не расходует
        return self._doc("X-ОТЧЁТ", self._report("СОСТОЯНИЕ СМЕНЫ")[1:], cashier, inn)

    def _cash_doc(self, title: str, amount: Decimal, sign: int, cashier: str, inn: str) -> ReceiptResult:
        self._begin()
        amount = Decimal(amount)
        if amount <= 0:
            raise KassaError("bad_receipt", "Сумма должна быть больше нуля")
        cash = Decimal(self.st["cash"])
        if sign < 0 and amount > cash:
            raise KassaError("bad_receipt", "В кассе нет такой суммы")
        self._ensure_shift(cashier, inn)
        self.st["cash"] = str(cash + sign * amount)
        return self._doc(title, [f"СУММА {_m(amount)}"], cashier, inn)

    def cash_in(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult:
        return self._cash_doc("ВНЕСЕНИЕ", amount, 1, cashier, inn)

    def cash_out(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult:
        return self._cash_doc("ВЫПЛАТА", amount, -1, cashier, inn)

    @staticmethod
    def _check(r: Receipt) -> None:
        def bad(text: str):
            raise KassaError("bad_receipt", text)

        if not r.sno:
            bad("Не указана система налогообложения")
        if not r.cashier:
            bad("Не указан кассир")
        if not r.lines:
            bad("Чек без позиций")
        if r.total <= 0 or any(ln.qty <= 0 for ln in r.lines):
            bad("Чек на нулевую сумму или количество")
        for ln in r.lines:
            if ln.tax_group is None:
                bad(f"«{ln.name}»: не задана налоговая группа")
            if not ln.subject:
                bad(f"«{ln.name}»: не задан признак предмета расчёта")
            if ln.section is None:
                bad(f"«{ln.name}»: не задана секция")
            if ln.discount < 0:
                bad(f"«{ln.name}»: сумма больше цены × количество")
        cashless = sum((p.amount for p in r.payments if p.kind == "cashless"), Decimal(0))
        if cashless > r.total:
            bad("Безналичная оплата больше суммы чека")
        if r.paid < r.total:
            bad("Оплата меньше суммы чека")

    def sell(self, receipt: Receipt) -> ReceiptResult:
        self._begin()
        if receipt.kind != ReceiptKind.SELL:
            raise KassaError("not_supported", "Эмулятор печатает только чеки прихода")
        self._check(receipt)
        self._ensure_shift(receipt.cashier, receipt.cashier_inn)
        cash = sum((p.amount for p in receipt.payments if p.kind == "cash"), Decimal(0))
        self.st["number"] += 1
        self.st["cash"] = str(Decimal(self.st["cash"]) + cash - receipt.change)
        self.st["income"] = str(Decimal(self.st["income"]) + receipt.total)
        body = [receipt.entity_name, f"ИНН {receipt.entity_inn}", f"СНО {receipt.sno}", "КАССОВЫЙ ЧЕК / ПРИХОД"]
        for ln in receipt.lines:
            body += [ln.name, f"  {ln.price} × {ln.qty} {ln.unit}"]
            if ln.discount > 0:
                body.append(f"  СКИДКА {_m(ln.discount)}")
            body += [f"  = {_m(ln.amount)}", f"  НАЛОГ. ГРУППА {ln.tax_group}  {ln.subject.upper()}",
                     f"  СПОСОБ РАСЧЁТА {ln.pay_method.tag}  СЕКЦИЯ {ln.section}"]
        body.append(f"ИТОГ {_m(receipt.total)}")
        for p in receipt.payments:
            body.append(f"{'НАЛИЧНЫМИ' if p.kind == 'cash' else 'БЕЗНАЛИЧНЫМИ'} {_m(p.amount)}")
        if receipt.change > 0:
            body.append(f"СДАЧА {_m(receipt.change)}")
        return self._doc("", body, receipt.cashier, receipt.cashier_inn)

    def cancel_receipt(self) -> None:
        self._begin()                           # эмулятор печатает чек целиком — открытых чеков не бывает
