"""Интерфейс драйвера купюроприёмника. Методы синхронные, вызываются только из потока службы
(`service.CashInService`); ошибки — только `AcceptorError`. О сеансах и деньгах драйвер не знает."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Iterable

from .model import AcceptorEvent, BillType


class CashAcceptor(ABC):
    @abstractmethod
    def open(self) -> None:
        """Занять порт."""

    @abstractmethod
    def close(self) -> None:
        """Освободить порт; повторный вызов безвреден."""

    @abstractmethod
    def identify(self) -> tuple[str, str]:
        """(модель и прошивка, серийный номер)."""

    @abstractmethod
    def bill_table(self) -> dict[int, BillType]: ...

    @abstractmethod
    def get_status(self) -> bytes:
        """Маски, которые приёмник считает действующими (для проверки порядка байт на настоящем приёмнике)."""

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def enable(self, types: Iterable[int]) -> None:
        """Принимать только эти типы, каждый — с удержанием до решения программы."""

    @abstractmethod
    def disable(self) -> None: ...

    @abstractmethod
    def poll(self) -> AcceptorEvent: ...

    @abstractmethod
    def stack(self) -> None:
        """Удерживаемую купюру — в кассету."""

    @abstractmethod
    def return_bill(self) -> None:
        """Удерживаемую купюру — клиенту."""


DRIVER_NAMES = {"": "нет", "ccnet": "CCNET (CashCode SM, MSM)"}

DEFAULTS = {"port": "COM7", "baudrate": 9600, "address": 3, "denominations": [50, 100, 200, 500, 1000, 2000, 5000],
            "max_amount": 5000, "currency_codes": ["RUB", "RUR", "RUS"], "cassette_capacity": 1000,
            "cassette_warn": 900}
