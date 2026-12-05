"""Протокол «2.0» (АЗТ 2.0, «Топаз-сервис», редакция 27): RS-485, 4800 бод, 7 бит, чётность, 2 стоп-бита.

Пакет запроса:  DEL  START  [ADDR ~ADDR]  CMD ~CMD  [DATA ~DATA ...]  ETX ETX  CS
Пакет ответа:   DEL  STX  DATA ~DATA ...  ETX ETX  CS     или короткий:  DEL  ACK|CAN|NAK
~X — комплементарный байт (поразрядная инверсия 7 бит), CS = XOR(обычных байт и одного ETX) | 0x40.
Адрес: стартовый байт задаёт смещение (STX — 0, BEL — 15, BS — 30, … DC4), байт адреса 0x21–0x2F — номер 1–15.
"""

from __future__ import annotations

from decimal import Decimal

from ..transport import Transport
from .common import (FillResult, LineSettings, NozzleStatus, PresetKind, ProtocolError, Rejected, State, Totals, money,
                     digits, dose_digits, from_digits)

DEL, STX, ETX, ACK, NAK, CAN, BEL = 0x7F, 0x02, 0x03, 0x06, 0x15, 0x18, 0x07

# Разрядность полных данных отпуска по идентификатору типа ТРК (команда '7'): литры, цена, стоимость
TYPE_DIGITS = {"A": (6, 4, 6), "B": (6, 6, 8), "C": (6, 4, 6), "D": (6, 4, 6), "E": (6, 4, 6),
               "F": (6, 4, 6), "G": (6, 6, 8), "H": (5, 4, 7)}

INTERNAL_ERRORS = {
    1: "ошибка энергонезависимой памяти", 2: "отключены все рукава ТРК", 3: "одинаковые сетевые адреса в одной ТРК",
    4: "неверный режим 3-го рукава", 5: "нужно отключить рукава 3 и 4 или режим «2-я сторона»",
    6: "неисправна гидроветвь", 7: "неисправен канал датчика расхода", 8: "неисправен электромеханический суммарник",
    9: "неисправен термодатчик топлива", 10: "недопустимая температура топлива", 11: "неисправен внутренний термодатчик",
    12: "потеря связи с модулем расширения", 13: "нет связи с СУ", 14: "мало модулей расширения", 15: "неисправно табло KOP-1",
}


def comp(b: int) -> int:
    return (~b) & 0x7F


def address_bytes(n: int) -> tuple[int, int]:
    """Сетевой номер рукава 1..225 -> (стартовый байт, байт адреса)."""
    if not 1 <= n <= 225:
        raise ValueError("Адрес рукава по протоколу 2.0 — от 1 до 225")
    group, pos = divmod(n - 1, 15)
    return (STX if group == 0 else BEL + group - 1), 0x21 + pos


def checksum(body: bytes) -> int:
    x = ETX
    for b in body:
        x ^= b
    return x | 0x40


def encode(addr: int | None, cmd: str, data: str | bytes = b"") -> bytes:
    """Пакет запроса. addr=None — широковещательная команда без адреса ('W', ']')."""
    data = data.encode("ascii") if isinstance(data, str) else data
    if addr is None:
        start, body = STX, bytes([ord(cmd)]) + data
    else:
        start, a = address_bytes(addr)
        body = bytes([a, ord(cmd)]) + data
    out = bytearray([DEL, start])
    for b in body:
        out += bytes([b, comp(b)])
    out += bytes([ETX, ETX, checksum(body)])
    return bytes(out)


def decode_request(frame: bytes) -> tuple[int | None, str, bytes]:
    """Разбор запроса (для имитатора колонки): -> (адрес 1..225 или None, команда, данные)."""
    i = 0
    while i < len(frame) and frame[i] == DEL:
        i += 1
    start = frame[i]
    body, i = bytearray(), i + 1
    while True:
        b = frame[i]
        if b == ETX:
            if frame[i + 1] != ETX or frame[i + 2] != checksum(body):
                raise ProtocolError("Неверный конец пакета или контрольная сумма")
            break
        if frame[i + 1] != comp(b):
            raise ProtocolError("Неверный комплементарный байт")
        body.append(b)
        i += 2
    if 0x21 <= body[0] <= 0x2F:
        group = 0 if start == STX else start - BEL + 1
        return group * 15 + body[0] - 0x20, chr(body[1]), bytes(body[2:])
    return None, chr(body[0]), bytes(body[1:])


def encode_response(data: bytes | None = None, short: int | None = None) -> bytes:
    if short is not None:
        return bytes([DEL, short])
    out = bytearray([DEL, STX])
    for b in data:
        out += bytes([b, comp(b)])
    out += bytes([ETX, ETX, checksum(data)])
    return bytes(out)


def read_response(t: Transport, timeout: float) -> tuple[str, bytes]:
    """-> ('DATA', данные) | ('ACK'|'CAN'|'NAK', b'')."""
    while True:
        b = t.read(1, timeout)
        if not b:
            raise ProtocolError("ТРК не отвечает")
        if b[0] != DEL:
            break
    first = b[0]
    if first in (ACK, CAN, NAK):
        return {ACK: "ACK", CAN: "CAN", NAK: "NAK"}[first], b""
    if first != STX:
        raise ProtocolError(f"Неожиданный байт в начале ответа: {first:#04x}")
    data = bytearray()
    while True:
        b = t.read(1, timeout)
        if not b:
            raise ProtocolError("Ответ ТРК оборвался")
        if b[0] == ETX:
            tail = t.read(2, timeout)
            if len(tail) < 2 or tail[0] != ETX:
                raise ProtocolError("Неверный конец ответа")
            if tail[1] != checksum(bytes(data)):
                raise ProtocolError("Неверная контрольная сумма ответа")
            break
        c = t.read(1, timeout)
        if not c or c[0] != comp(b[0]):
            raise ProtocolError("Неверный комплементарный байт в ответе")
        data.append(b[0])
    if len(data) == 1 and data[0] in (ACK, CAN, NAK):           # вариант 3 (с номером пакета)
        return {ACK: "ACK", CAN: "CAN", NAK: "NAK"}[data[0]], b""
    return "DATA", bytes(data)


class Topaz20:
    """Управление рукавами по протоколу 2.0. Адрес — сетевой номер рукава."""

    name = "АЗТ 2.0 (Топаз)"
    volume_step = Decimal("0.01")          # литры с сотыми: денежная доза округляется до 0,01 л

    def __init__(self, transport: Transport, settings: LineSettings):
        self.t = transport
        self.s = settings
        self.cur = settings.currency_decimals
        self.types: dict[int, str] = {}
        self.prices: dict[int, Decimal] = {}
        self.presets: dict[int, tuple[PresetKind, Decimal]] = {}

    @property
    def price_decimals(self) -> int:
        """Знаков цены на колонке (цена уходит с округлением HALF_UP до них)."""
        return int(self.cur)

    # ---------- обмен ----------

    def exchange(self, addr: int | None, cmd: str, data: str = "", expect_answer: bool = True) -> tuple[str, bytes]:
        frame = encode(addr, cmd, data)
        last: Exception | None = None
        with self.t.lock:
            for _ in range(max(1, self.s.retries)):
                self.t.flush_input()
                self.t.write(frame)
                if not expect_answer:
                    return "NONE", b""
                try:
                    return read_response(self.t, self.s.timeout)
                except ProtocolError as e:
                    last = e
        raise ProtocolError(f"Рукав {addr}, команда '{cmd}': {last}")

    def command(self, addr: int, cmd: str, data: str = "", what: str = "") -> None:
        kind, _ = self.exchange(addr, cmd, data)
        if kind == "CAN":
            raise Rejected(f"ТРК отклонила команду «{what or cmd}» в текущем состоянии", "CAN")
        if kind == "NAK":
            raise Rejected(f"ТРК не поддерживает команду «{what or cmd}»", "NAK")
        if kind != "ACK":
            raise ProtocolError(f"Неожиданный ответ на команду «{what or cmd}»")

    def query(self, addr: int, cmd: str, data: str = "", what: str = "") -> str:
        kind, payload = self.exchange(addr, cmd, data)
        if kind != "DATA":
            raise Rejected(f"Нет данных на запрос «{what or cmd}» ({kind})", kind)
        return payload.decode("ascii")

    # ---------- справочные запросы ----------

    def pump_type(self, addr: int) -> str:
        if addr not in self.types:
            try:
                self.types[addr] = self.query(addr, "7", what="тип ТРК")[:1] or "H"
            except Rejected:
                self.types[addr] = "H"
        return self.types[addr]

    def protocol_version(self, addr: int) -> str:
        return self.query(addr, "P", what="версия протокола")

    def transaction_no(self, addr: int) -> str:
        return self.query(addr, "Y", what="номер транзакции")

    def internal_error(self, addr: int) -> str:
        kind, payload = self.exchange(addr, "\\")
        if kind == "CAN":
            return ""
        code = int(payload[:3].decode()) if payload[:3].isdigit() else 0
        return f"{code}: {INTERNAL_ERRORS.get(code, 'неизвестная ошибка')}"

    # ---------- состояние ----------

    def poll(self, addr: int) -> NozzleStatus:
        try:
            raw = self.query(addr, "1", what="статус")
        except ProtocolError:
            return NozzleStatus(State.OFFLINE, error="нет ответа")
        st = raw[:1]
        reason = raw[1:2] or "0"
        flags = ord(raw[2]) & 0x0F if len(raw) > 2 else 0
        price = self.prices.get(addr)
        ns = NozzleStatus(State.ERROR, price=price, raw=raw)
        if st == "0":
            ns.state = State.IDLE
        elif st == "1":
            ns.state, ns.nozzle_up = State.CALLING, True
        elif st == "2":
            ns.state = State.AUTHORIZED
        elif st == "3":
            ns.state, ns.nozzle_up = State.FUELING, True
            ns.volume = self.current_volume(addr)
        elif st == "4":
            ns.state, ns.overfill = State.FINISHED, reason == "1"
            ns.volume = self.current_volume(addr)
        elif st == "8":
            ns.state = State.BMU_PRESET
        else:
            ns.error = f"неизвестный статус «{st}»"
        if flags & 1:
            ns.error = "внутренняя ошибка ТРК: " + (self.internal_error(addr) or "?")
        if price is not None and ns.state in (State.FUELING, State.FINISHED):
            ns.amount = money(ns.volume * price, self.cur)
        return ns

    def current_volume(self, addr: int) -> Decimal:
        raw = self.query(addr, "4", what="текущие данные отпуска")
        return from_digits(raw[1:6], 2)

    # ---------- управление ----------

    def set_price(self, addr: int, price: Decimal) -> None:
        try:
            data = digits(price, 4, self.cur)
        except ValueError:
            # цена не помещается в формат: старший разряд потерялся бы (170,00 -> «7000» = 70,00) — мы не отправляем
            fmt = f"{4 - self.cur}.{self.cur}"
            raise Rejected(f"Цена {price} не помещается в формат цены {fmt} (4 цифры). Для цен от 100 ₽ на колонке "
                           f"нужен формат 3.1 (параметры 440/445 Топаз), а в настройках линии currency_decimals = 1",
                           "PRICE_FORMAT") from None
        self.command(addr, "Q", data, "установка цены")
        self.prices[addr] = Decimal(price)

    def preset(self, addr: int, kind: PresetKind, value: Decimal, price: Decimal) -> None:
        """Цена -> доза -> санкционирование (+ безусловный пуск, если кран уже снят).

        Порядок проверен на стенде: Q (цена) -> T (доза, 5 цифр без признака
        полного бака) -> '2' -> 'V', если клиент снял кран до оплаты. Допустимо в статусах '0' и '1'.
        """
        if kind == PresetKind.MONEY:             # формат дозы — до первой команды: не помещается — отказ
            cmd, data, what = "S", dose_digits(value, 6, self.cur, "₽"), "доза в рублях"
        elif kind == PresetKind.VOLUME:
            cmd, data, what = "T", dose_digits(value, 5, 2, "л"), "доза в литрах"
        else:                                    # до полного бака; value — ограничение дозы (0 — максимум ТРК)
            limit = value if value and value > 0 else Decimal("990")
            cmd, data, what = "T", dose_digits(limit, 5, 2, "л") + "1", "доза до полного бака"
        nozzle_up = self.query(addr, "1", what="статус")[:1] == "1"
        self.set_price(addr, price)
        self.command(addr, cmd, data, what)
        self.presets[addr] = (kind, Decimal(value))
        self.command(addr, "2", what="санкционирование")
        if nozzle_up and self.s.extra.get("direct_start", True):
            try:                                 # иначе колонка ждёт, пока клиент перевесит кран
                self.command(addr, "V", what="безусловный пуск")
            except Rejected:
                pass                             # пуск запрещён настройками ТРК — налив после перевеса крана

    def authorize(self, addr: int) -> None:
        """Разрешить дозу, заданную с пульта колонки (статус '8')."""
        self.command(addr, "2", what="санкционирование")

    def stop(self, addr: int) -> None:
        self.command(addr, "3", what="сброс (останов)")

    @property
    def topup_mode(self) -> str:
        """before_confirm — «U» до подтверждения «8»; confirm_first — сразу «8», долив позже («U» + «2»)."""
        return self.s.extra.get("topup_mode", "before_confirm")

    def confirm(self, addr: int) -> FillResult:
        """Подтвердить налив («8»), не закрывая продажу: итоги вернуть, колонка свободна, долив — командой «U»."""
        return self.finish(addr)

    def resume(self, addr: int) -> None:
        """Долив недолитой дозы (до «8» или после — колонка должна помнить дозу)."""
        self.command(addr, "U", what="долив дозы")
        self.command(addr, "2", what="санкционирование")

    def start(self, addr: int) -> None:
        """Безусловный пуск без снятия крана (если разрешено настройками ТРК)."""
        self.command(addr, "V", what="безусловный старт")

    def read_dose(self, addr: int) -> Decimal:
        return from_digits(self.query(addr, "X", what="заданная доза")[1:6], 2)

    def fill_data(self, addr: int) -> FillResult:
        raw = self.query(addr, "5", what="полные данные отпуска")
        L, M, T = TYPE_DIGITS.get(self.pump_type(addr), TYPE_DIGITS["H"])
        if len(raw) < L + T + M:
            L, M, T = (5, 4, 7) if len(raw) == 16 else (6, 6, 8) if len(raw) >= 20 else (6, 4, 6)
        vol = from_digits(raw[:L], 2)
        amount = from_digits(raw[L:L + T], self.cur)
        price = from_digits(raw[L + T:L + T + M], self.cur)
        return FillResult(vol, amount, price)

    def finish(self, addr: int) -> FillResult:
        """Итоги налива + подтверждение записи (статус '4' -> '0'/'1')."""
        for _ in range(3):
            res = self.fill_data(addr)
            try:
                trn = self.transaction_no(addr)
            except (Rejected, ProtocolError):
                trn = ""
            kind, _ = self.exchange(addr, "8")
            if kind == "ACK":
                res.transaction = trn
                self.presets.pop(addr, None)
                return res
            if kind == "NAK":
                raise Rejected("ТРК не поддерживает подтверждение итогов", "NAK")
        raise Rejected("ТРК не подтвердила запись итогов (данные менялись)", "CAN")

    def cancel(self, addr: int) -> None:
        """Отменить заданную дозу (статусы '2', '8')."""
        self.command(addr, "3", what="сброс")
        self.presets.pop(addr, None)

    def totals(self, addr: int) -> Totals:
        raw = self.query(addr, "6", what="суммарники")
        n = len(raw) // 2
        return Totals(from_digits(raw[:n], 2), from_digits(raw[n:2 * n], self.cur))
