"""Интерфейс драйвера кассы. Ядро знает только его; драйверы — эмулятор, позже Посцентр и АТОЛ 10.

Методы синхронные и вызываются только из потока службы кассы (`service.KassaService`). Ошибки — только `KassaError`."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal

from .model import KassaStatus, Receipt, ReceiptResult


class Kassa(ABC):
    @abstractmethod
    def open(self) -> None:
        """Подключиться к ККТ (занять порт)."""

    @abstractmethod
    def close(self) -> None:
        """Отключиться и освободить порт; повторный вызов безвреден."""

    @abstractmethod
    def status(self) -> KassaStatus: ...

    @abstractmethod
    def open_shift(self, cashier: str, inn: str) -> ReceiptResult: ...

    @abstractmethod
    def close_shift(self, cashier: str, inn: str) -> ReceiptResult:
        """Z-отчёт: закрыть смену."""

    @abstractmethod
    def report_x(self, cashier: str, inn: str) -> ReceiptResult: ...

    @abstractmethod
    def cash_in(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult: ...

    @abstractmethod
    def cash_out(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult: ...

    @abstractmethod
    def sell(self, receipt: Receipt) -> ReceiptResult: ...

    @abstractmethod
    def cancel_receipt(self) -> None:
        """Аннулировать открытый (недопечатанный) чек."""


def _drivers() -> dict[str, type[Kassa]]:
    from .emul import EmulKassa         # здесь, а не наверху: драйверы сами импортируют этот модуль
    from .atol import AtolKassa
    from .poscenter import PoscenterKassa
    return {"emul": EmulKassa, "poscenter": PoscenterKassa, "atol": AtolKassa}


DRIVER_NAMES = {"": "нет", "emul": "Эмулятор ККТ", "poscenter": "Посцентр (Штрих, Ритейл)", "atol": "АТОЛ 10"}


def make_kassa(kassa_cfg: dict | None) -> Kassa | None:
    """Драйвер по разделу `kassa` конфига; кассы нет (`driver` пуст) — None."""
    cfg = kassa_cfg or {}
    name = cfg.get("driver") or ""
    if not name:
        return None
    drivers = _drivers()
    if name not in drivers:
        raise ValueError(f"Неизвестный драйвер кассы «{name}»")
    params = cfg.get(name) or {}
    if name == "emul":
        return drivers[name](state_file=params.get("state_file"), receipts_file=params.get("receipts_file"),
                             commands_file=params.get("commands_file"))
    return drivers[name](params)
