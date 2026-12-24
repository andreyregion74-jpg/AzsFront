"""Данные купюроприёмника. Без Qt и без сведений о порте."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


class AcceptorError(Exception):
    """Ошибка приёмника: offline — нет ответа или порта; bad_frame — битый ответ; nak — команда не принята;
    not_supported — приёмник так не умеет."""

    def __init__(self, code: str, text: str = ""):
        super().__init__(text or code)
        self.code = code
        self.text = text or code


@dataclass(frozen=True)
class BillType:
    index: int              # номер типа в таблице приёмника
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class AcceptorEvent:
    """Ответ на опрос: код состояния и его байт (тип купюры, причина отказа, неисправность)."""
    code: int
    data: int | None = None


@dataclass(frozen=True)
class AcceptorStatus:
    online: bool = False
    ready: bool = False             # можно предлагать наличные
    text: str = ""
    model: str = ""
    serial: str = ""
    denominations: tuple = ()       # номиналы из таблицы приёмника
    cassette: int = 0               # купюр в кассете по нашему счёту
