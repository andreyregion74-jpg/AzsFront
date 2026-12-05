"""Общая модель для всех протоколов ТРК: единые состояния пистолета, результат налива, ошибки."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum


class State(str, Enum):
    """Единое состояние рукава (пистолета) — одинаковое для всех протоколов."""

    OFFLINE = "нет связи"
    IDLE = "свободна"              # кран повешен, дозы нет
    CALLING = "кран снят"          # кран снят, ждёт разрешения (оплаты)
    AUTHORIZED = "разрешено"       # доза задана и санкционирована, ждём пуска/снятия крана
    FUELING = "налив"
    STOPPED = "остановлена"        # налив прерван (кран повесили / стоп) — можно долить или закрыть
    FINISHED = "налив окончен"     # итоги налива ждут подтверждения системой
    BMU_PRESET = "доза с пульта"   # доза задана с блока местного управления, ждёт подтверждения
    ERROR = "ошибка"


class PresetKind(str, Enum):
    VOLUME = "литры"
    MONEY = "рубли"
    FULL = "полный бак"


@dataclass
class NozzleStatus:
    state: State
    nozzle_up: bool = False
    volume: Decimal = Decimal(0)          # отпущено литров (текущий налив)
    amount: Decimal | None = None         # стоимость, если колонка её сообщает
    price: Decimal | None = None
    remaining: Decimal | None = None      # остаток дозы (Искра в режиме «остаток»)
    overfill: bool = False                # перелив / несанкционированный отпуск
    error: str = ""
    raw: str = ""                         # исходный код состояния протокола — для журнала и пусконаладки


@dataclass
class FillResult:
    volume: Decimal
    amount: Decimal
    price: Decimal
    overfill: bool = False
    transaction: str = ""


@dataclass
class Totals:
    volume: Decimal
    amount: Decimal | None = None
    valid: bool = True


class ProtocolError(Exception):
    """Ошибка обмена: нет ответа, битый пакет, неверная контрольная сумма."""


class Rejected(Exception):
    """ТРК приняла команду, но отказалась выполнять (CAN / NAK / код ошибки)."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


@dataclass
class LineSettings:
    """Параметры линии связи и формата чисел (у разных колонок и прошивок отличаются)."""

    protocol: str = "topaz20"       # topaz20 (АЗТ 2.0) | iskra
    port: str = "COM1"              # COM-порт, «tcp://host:port» или «emulator»
    baudrate: int = 4800
    bytesize: int = 7
    parity: str = "E"               # N | E | O
    stopbits: int = 2
    timeout: float = 0.4            # тайм-аут ответа, с (для 2.0 — 400 мс по протоколу)
    retries: int = 3
    currency_decimals: int = 2      # знаков после запятой в цене/сумме: 2, или 1 для цен > 100 ₽ (формат 3.1)
    volume_decimals: int = 2        # протокол 2.0: литры всегда с сотыми
    iskra_volume_mode: str = "auto" # Искра: auto | remaining (остаток дозы) | dispensed (отпущенная доза)
    extra: dict = field(default_factory=dict)


def money(x: Decimal | float | int | str, places: int = 2) -> Decimal:
    q = Decimal(1).scaleb(-places)
    return Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP)


def digits(value: Decimal | int | str, count: int, decimals: int) -> str:
    """Число -> строка из count цифр с decimals знаками после (неявной) запятой: 12.5, 4, 2 -> '1250'."""
    n = int((Decimal(str(value)) * (10 ** decimals)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if n < 0 or n >= 10 ** count:
        raise ValueError(f"Число {value} не помещается в {count} разрядов ({decimals} после запятой)")
    return str(n).zfill(count)


def dose_digits(value, count: int, decimals: int, unit: str) -> str:
    """digits() для дозы: не помещается — понятный отказ колонки, а не ValueError в потоке операции."""
    try:
        return digits(value, count, decimals)
    except ValueError:
        top = (Decimal(10) ** count - 1).scaleb(-decimals)
        raise Rejected(f"Доза {value} {unit} не помещается в формат колонки (не больше {top} {unit})",
                       "DOSE_FORMAT") from None


def from_digits(s: str, decimals: int) -> Decimal:
    return Decimal(int(s)).scaleb(-decimals)
