"""Данные кассы: чек, позиция, оплата, результат, состояние ККТ, ошибки. Без Qt.

Всё переводится в JSON и обратно (`to_dict` / `from_dict`, Decimal — строкой): драйвер, которому нужен свой процесс
(32-битный COM Посцентра), получит те же данные без потерь."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from decimal import Decimal
from enum import Enum

from ..protocols.common import money


class ReceiptKind(str, Enum):
    SELL = "sell"                   # приход
    SELL_RETURN = "sell_return"     # возврат прихода (заложено)
    ADVANCE = "advance"             # чек аванса (заложено)


class PayMethod(str, Enum):
    FULL = "full"                   # полный расчёт
    ADVANCE = "advance"             # аванс

    @property
    def tag(self) -> int:
        """Значение тега 1214 «признак способа расчёта»."""
        return {PayMethod.FULL: 4, PayMethod.ADVANCE: 3}[self]


def _plain(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return value


class _Data:
    """to_dict / from_dict по аннотациям полей: Decimal, перечисления и вложенные списки данных."""

    _decimals: tuple[str, ...] = ()
    _enums: dict[str, type] = {}
    _lists: dict[str, type] = {}

    def to_dict(self) -> dict:
        return {f.name: _plain(getattr(self, f.name)) for f in fields(self)}

    @classmethod
    def from_dict(cls, d: dict):
        kw = {}
        for f in fields(cls):
            if f.name not in d:
                continue
            v = d[f.name]
            if f.name in cls._decimals and v is not None:
                v = Decimal(str(v))
            elif f.name in cls._enums:
                v = cls._enums[f.name](v)
            elif f.name in cls._lists:
                v = [cls._lists[f.name].from_dict(x) for x in v]
            kw[f.name] = v
        return cls(**kw)


@dataclass
class ReceiptLine(_Data):
    name: str
    price: Decimal
    qty: Decimal
    amount: Decimal                 # сумма позиции (с учётом скидки)
    tax_group: int | None           # налоговая группа ККТ
    subject: str                    # признак предмета расчёта (1212)
    section: int | None
    pay_method: PayMethod = PayMethod.FULL
    unit: str = "л"

    _decimals = ("price", "qty", "amount")
    _enums = {"pay_method": PayMethod}

    @property
    def discount(self) -> Decimal:
        return money(self.price * self.qty) - self.amount


@dataclass
class Payment(_Data):
    kind: str                       # "cash" | "cashless"
    amount: Decimal

    _decimals = ("amount",)


@dataclass
class Receipt(_Data):
    kind: ReceiptKind
    sno: str
    cashier: str
    cashier_inn: str
    lines: list[ReceiptLine] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    fact: bool = False              # чек по факту
    entity_name: str = ""
    entity_inn: str = ""
    ref: str = ""                   # исходная продажа (для возврата)

    _enums = {"kind": ReceiptKind}
    _lists = {"lines": ReceiptLine, "payments": Payment}

    @property
    def total(self) -> Decimal:
        return sum((ln.amount for ln in self.lines), Decimal(0))

    @property
    def paid(self) -> Decimal:
        return sum((p.amount for p in self.payments), Decimal(0))

    @property
    def change(self) -> Decimal:
        return max(Decimal(0), self.paid - self.total)


@dataclass
class ReceiptResult(_Data):
    fd: int                         # номер фискального документа
    fp: str                         # фискальный признак
    shift: int
    number: int                     # номер чека за смену
    at: str                         # дата и время ККТ
    text: str = ""                  # образ документа


@dataclass
class KassaStatus(_Data):
    online: bool
    shift_open: bool = False
    shift_no: int = 0
    shift_opened_at: str = ""
    shift_hours: float = 0.0
    receipts_in_shift: int = 0
    cash: Decimal = Decimal(0)
    paper: bool = True
    fn_full: bool = False
    model: str = ""
    serial: str = ""

    _decimals = ("cash",)

    @property
    def shift_over_24h(self) -> bool:
        return self.shift_open and self.shift_hours >= 24


ERROR_TEXTS = {
    "offline": "Касса не отвечает",
    "no_paper": "Кончилась бумага в кассе",
    "shift_24h": "Смена на кассе больше 24 часов — снимите Z-отчёт",
    "fn_full": "Фискальный накопитель заполнен",
    "bad_receipt": "Чек не прошёл проверку",
    "not_supported": "Операция не поддерживается",
    "timeout": "Касса не ответила вовремя",
}


class KassaError(Exception):
    def __init__(self, code: str, text: str = ""):
        self.code = code
        self.text = text or ERROR_TEXTS.get(code, code)
        super().__init__(self.text)

    def __str__(self) -> str:
        return self.text
