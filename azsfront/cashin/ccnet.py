"""Протокол CCNET (CashCode SM, MSM и совместимые): RS-232, 9600 8N1, обмен ведёт программа.

Кадр: `02 | адрес | длина всего кадра | данные | CRC младший, старший`. Собрано по открытым описаниям; на настоящем
приёмнике не проверено (см. `type_mask`: порядок байт маски)."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Iterable

from ..protocols.common import ProtocolError
from ..transport import Transport
from .base import CashAcceptor
from .model import AcceptorError, AcceptorEvent, BillType

SYNC, ADDRESS = 0x02, 0x03
ACK, NAK, ILLEGAL = 0x00, 0xFF, 0x30
RESET, GET_STATUS, POLL, ENABLE, STACK, RETURN, IDENTIFY, BILL_TABLE = 0x30, 0x31, 0x33, 0x34, 0x35, 0x36, 0x37, 0x41

# ответы на опрос
POWER_UP, POWER_UP_VALIDATOR, POWER_UP_STACKER, INITIALIZE = 0x10, 0x11, 0x12, 0x13
IDLE, ACCEPTING, STACKING, RETURNING, DISABLED, HOLDING, BUSY, REJECTING = (0x14, 0x15, 0x17, 0x18, 0x19, 0x1A, 0x1B,
                                                                            0x1C)
FULL, CASSETTE_OUT, JAM, CASSETTE_JAM, CHEATED, PAUSE, FAILURE = 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47
ESCROW, STACKED, RETURNED = 0x80, 0x81, 0x82

FAULTS = {FULL: "кассета полна", CASSETTE_OUT: "кассета снята", JAM: "замята купюра в приёмнике",
          CASSETTE_JAM: "замята купюра в кассете", CHEATED: "попытка обмана", PAUSE: "пауза",
          FAILURE: "неисправность приёмника"}
REJECTS = {0x60: "вставлена криво", 0x61: "магнитный датчик", 0x62: "купюра осталась в приёмнике",
           0x63: "несколько купюр сразу", 0x64: "сбой протяжки", 0x65: "не распознана", 0x66: "не прошла проверку",
           0x67: "оптический датчик", 0x68: "этот номинал не принимается", 0x69: "ёмкостный датчик",
           0x6A: "сбой работы", 0x6C: "неверная длина", 0x6D: "проверка ультрафиолетом"}

TYPES = 24


def _crc_row(value: int) -> int:
    for _ in range(8):
        value = (value >> 1) ^ 0x8408 if value & 1 else value >> 1
    return value


_CRC = [_crc_row(i) for i in range(256)]


def crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc = (crc >> 8) ^ _CRC[(crc ^ byte) & 0xFF]
    return crc


def frame(data: bytes, address: int = ADDRESS) -> bytes:
    head = bytes([SYNC, address, len(data) + 5]) + data
    return head + crc16(head).to_bytes(2, "little")


ACK_FRAME = frame(bytes([ACK]))


def unframe(raw: bytes) -> bytes:
    """Данные кадра; битый кадр — AcceptorError("bad_frame")."""
    if len(raw) < 6 or raw[0] != SYNC or raw[2] != len(raw):
        raise AcceptorError("bad_frame", "неполный ответ приёмника")
    if crc16(raw[:-2]) != int.from_bytes(raw[-2:], "little"):
        raise AcceptorError("bad_frame", "неверная контрольная сумма")
    return raw[3:-2]


def split_frame(buf: bytearray) -> bytes | None:
    """Забрать из потока следующий целый кадр (мусор до `02` отбрасывается); не хватает байт — None."""
    while True:
        i = buf.find(SYNC)
        if i < 0:
            buf.clear()
            return None
        del buf[:i]
        if len(buf) < 3:
            return None
        if buf[2] < 6:                      # такой длины не бывает — это не начало кадра
            del buf[0]
            continue
        if len(buf) < buf[2]:
            return None
        raw = bytes(buf[:buf[2]])
        del buf[:len(raw)]
        return raw


def parse_table(data: bytes) -> dict[int, BillType]:
    """24 записи по 5 байт: число, 3 буквы валюты, степень десяти. Пустые записи пропускаются."""
    if len(data) < TYPES * 5:
        raise AcceptorError("bad_frame", "короткая таблица купюр")
    out = {}
    for i in range(TYPES):
        mantissa, currency, power = data[i * 5], data[i * 5 + 1:i * 5 + 4], data[i * 5 + 4]
        if mantissa and power <= 6:
            out[i] = BillType(i, Decimal(mantissa * 10 ** power), currency.decode("ascii", "replace").strip("\0 "))
    return out


def type_mask(types: Iterable[int]) -> bytes:
    """Маска разрешённых типов и такая же маска удержания; старшие типы идут первыми (23…16, 15…8, 7…0).
    Порядок байт в открытых источниках описан по-разному — на настоящем приёмнике сверить с GET STATUS."""
    bits = sum(1 << t for t in set(types) if 0 <= t < TYPES)
    return bits.to_bytes(3, "big") * 2


class CcnetAcceptor(CashAcceptor):
    def __init__(self, transport: Transport, address: int = ADDRESS, timeout: float = 0.3):
        self.transport, self.address, self.timeout = transport, address, timeout

    def open(self) -> None:
        try:
            self.transport.open()
        except (OSError, ProtocolError, ValueError) as e:
            raise AcceptorError("offline", str(e)) from e

    def close(self) -> None:
        try:
            self.transport.close()
        except OSError:
            pass

    def _read(self) -> bytes:
        deadline = time.monotonic() + self.timeout
        while True:
            first = self.transport.read(1, max(0.0, deadline - time.monotonic()))
            if not first:
                raise AcceptorError("offline", "приёмник не отвечает")
            if first[0] == SYNC:
                break
        head = first + self.transport.read(2, self.timeout)
        if len(head) < 3 or head[2] < 6:
            raise AcceptorError("bad_frame", "неполный ответ приёмника")
        return unframe(head + self.transport.read(head[2] - 3, self.timeout))

    def _ask(self, data: bytes, confirm: bool) -> bytes:
        """`confirm` — подтвердить ответ: без этого приёмник повторяет событие."""
        try:
            self.transport.flush_input()
            self.transport.write(frame(data, self.address))
            answer = self._read()
            if confirm:
                self.transport.write(frame(bytes([ACK]), self.address))
            return answer
        except (OSError, ProtocolError) as e:
            raise AcceptorError("offline", str(e)) from e

    def _command(self, *data: int) -> None:
        answer = self._ask(bytes(data), confirm=False)
        if answer != bytes([ACK]):
            raise AcceptorError("nak", f"команда {data[0]:02X} не принята: {answer.hex(' ').upper()}")

    def identify(self) -> tuple[str, str]:
        data = self._ask(bytes([IDENTIFY]), confirm=True)
        text = data.decode("ascii", "replace")
        return text[:15].strip("\0 "), text[15:27].strip("\0 ")

    def bill_table(self) -> dict[int, BillType]:
        return parse_table(self._ask(bytes([BILL_TABLE]), confirm=True))

    def get_status(self) -> bytes:
        return self._ask(bytes([GET_STATUS]), confirm=True)

    def reset(self) -> None:
        self._command(RESET)

    def enable(self, types: Iterable[int]) -> None:
        self._command(ENABLE, *type_mask(types))

    def disable(self) -> None:
        self._command(ENABLE, *type_mask([]))

    def poll(self) -> AcceptorEvent:
        data = self._ask(bytes([POLL]), confirm=True)
        return AcceptorEvent(data[0], data[1] if len(data) > 1 else None)

    def stack(self) -> None:
        self._command(STACK)

    def return_bill(self) -> None:
        self._command(RETURN)
