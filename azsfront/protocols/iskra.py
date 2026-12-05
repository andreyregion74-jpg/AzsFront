"""Протокол «Искра» (расширение Искра 1.72, контроллеры «Топаз»): 8N1, 9600 бод по умолчанию.

Пакет (запрос и ответ одинаковые, 23 байта):
SOH  TRK(2 hex)  CMD  STX  PRICE(6)  VOLUME(6)  ERROR(2)  CODE(2)  ETX  CRC
CRC = XOR всех байт от TRK до ETX включительно (без SOH). Адресация — по рукавам (1..127, в hex: 27 -> '1B').
Числа по умолчанию десятичные с ведущими нулями: цена 4.2, объём 3.3, стоимость 4.2.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..transport import Transport
from .common import (FillResult, LineSettings, NozzleStatus, PresetKind, ProtocolError, Rejected, State, Totals, money,
                     digits, dose_digits, from_digits)

SOH, STX, ETX = 0x01, 0x02, 0x03
FRAME_LEN = 23

ERRORS = {
    "00": "нет ошибок", "02": "недопустимая команда в этом состоянии ТРК", "10": "параметр не существует",
    "11": "параметр только для чтения", "12": "неверное значение параметра", "13": "параметр не может быть прочитан",
    "14": "не задан или неверный пароль для записи", "15": "контроллер не готов к настройке",
}
STATES = {"1": "готовность к пуску", "3": "пуск (налив)", "4": "останов", "5": "сброс (дозы нет)", "6": "авария",
          "7": "останов полного бака", "8": "литровая доза с БМУ", "9": "денежная доза с БМУ"}


@dataclass
class Frame:
    trk: int
    cmd: str
    price: str = "000000"
    volume: str = "000000"
    error: str = "00"
    code: str = "00"

    def encode(self) -> bytes:
        body = (f"{self.trk:02X}{self.cmd}".encode("ascii") + bytes([STX]) +
                f"{self.price:>06}{self.volume:>06}{self.error:>02}{self.code:>02}".encode("ascii") + bytes([ETX]))
        crc = 0
        for b in body:
            crc ^= b
        return bytes([SOH]) + body + bytes([crc])

    @classmethod
    def decode(cls, raw: bytes) -> "Frame":
        if len(raw) != FRAME_LEN or raw[0] != SOH or raw[4] != STX or raw[21] != ETX:
            raise ProtocolError("Неверный формат пакета Искра")
        crc = 0
        for b in raw[1:22]:
            crc ^= b
        if crc != raw[22]:
            raise ProtocolError("Неверная контрольная сумма пакета Искра")
        s = raw[1:22].decode("ascii")
        return cls(int(s[0:2], 16), s[2], s[4:10], s[10:16], s[16:18], s[18:20])


def read_frame(t: Transport, timeout: float) -> Frame:
    while True:
        b = t.read(1, timeout)
        if not b:
            raise ProtocolError("Контроллер ТРК не отвечает")
        if b[0] == SOH:
            break
    rest = t.read(FRAME_LEN - 1, timeout)
    return Frame.decode(b + rest)


class Iskra:
    name = "Искра"

    def __init__(self, transport: Transport, settings: LineSettings):
        self.t = transport
        self.s = settings
        self.price_dec = int(settings.extra.get("iskra_price_decimals", 2))
        self.money_dec = int(settings.extra.get("iskra_money_decimals", 2))
        self.vol_dec = int(settings.extra.get("iskra_volume_decimals", 3))
        self.volume_step = Decimal(1).scaleb(-self.vol_dec)   # шаг литров денежной дозы
        self.mode = settings.iskra_volume_mode          # auto | remaining | dispensed
        self.link_flag = bool(settings.extra.get("iskra_link_flag", True))     # бит «нет связи КУ с колонкой» → нет связи
        counter = settings.extra.get("iskra_counter_decimals")
        # формат объёма 3.3 -> суммарник 6.2, иначе (8-Y).Y; явный делитель счётчиков — как задан
        self.counter_dec = int(counter) if counter is not None else (2 if self.vol_dec == 3 else self.vol_dec)
        self.presets: dict[int, tuple[PresetKind, Decimal]] = {}   # вид дозы и принятая доза в литрах
        self.last: dict[int, NozzleStatus] = {}
        self._seen: dict[int, Decimal] = {}

    @property
    def price_decimals(self) -> int:
        """Знаков цены на колонке (цена уходит с округлением HALF_UP до них)."""
        return int(self.price_dec)

    # ---------- обмен ----------

    def exchange(self, frame: Frame) -> Frame:
        last: Exception | None = None
        with self.t.lock:
            for _ in range(max(1, self.s.retries)):
                self.t.flush_input()
                self.t.write(frame.encode())
                try:
                    ans = read_frame(self.t, self.s.timeout)
                except ProtocolError as e:
                    last = e
                    continue
                if ans.trk != frame.trk or ans.cmd != frame.cmd:
                    last = ProtocolError("Ответ от другого рукава/на другую команду")
                    continue
                return ans
        raise ProtocolError(f"Рукав {frame.trk}, команда '{frame.cmd}': {last}")

    def command(self, addr: int, cmd: str, what: str, **fields) -> Frame:
        ans = self.exchange(Frame(addr, cmd, **fields))
        if ans.error not in ("00", "0"):
            raise Rejected(f"«{what}»: {ERRORS.get(ans.error, 'ошибка ' + ans.error)}", ans.error)
        return ans

    # ---------- состояние ----------

    def _dispensed(self, addr: int, reported: Decimal, c2: str) -> tuple[Decimal, Decimal | None]:
        """Отпущено литров и остаток дозы — с учётом режима «Данные отпуска» контроллера."""
        kind, dose = self.presets.get(addr, (None, None))
        if kind == PresetKind.FULL or dose is None or self.mode == "dispensed":
            return reported, None
        if self.mode == "auto" and c2 == "3" and reported < dose / 2 and addr not in self._seen:
            return reported, None                   # режим ещё не ясен: малое значение в начале — это «отпущено»
        if c2 == "5":                               # сброс: в режиме «остаток» 0 = всё налито
            return (dose if reported == 0 else reported), Decimal(0)
        return max(dose - reported, Decimal(0)), reported

    def _detect_mode(self, addr: int, reported: Decimal, c2: str) -> None:
        """Параметр контроллера «Данные отпуска» (остаток дозы / отпущенная доза) — определяем по поведению:
        в «готовности» остаток равен дозе, а отпущенное — нулю; во время налива остаток убывает, отпущенное растёт."""
        kind, dose = self.presets[addr]
        if kind == PresetKind.FULL or not dose:
            return
        if c2 == "1":
            if reported == dose:
                self.mode = "remaining"
            elif reported == 0:
                self.mode = "dispensed"
        elif c2 == "3":
            prev = self._seen.get(addr)
            if prev is not None and reported != prev:
                self.mode = "remaining" if reported < prev else "dispensed"
            self._seen[addr] = reported

    def poll(self, addr: int) -> NozzleStatus:
        try:
            ans = self.exchange(Frame(addr, "T"))
        except ProtocolError:
            return NozzleStatus(State.OFFLINE, error="нет ответа")
        c1 = int(ans.code[0], 16) if ans.code[0] in "0123456789ABCDEFabcdef" else 0
        c2 = ans.code[1]
        price = from_digits(ans.price, self.price_dec)
        reported = from_digits(ans.volume, self.vol_dec)
        ns = NozzleStatus(State.ERROR, nozzle_up=bool(c1 & 1), price=price, raw=f"{ans.code} {STATES.get(c2, '')}")
        if ans.error not in ("00", "0"):
            ns.error = ERRORS.get(ans.error, "ошибка " + ans.error)
            return ns
        if c1 & 2 and self.link_flag:
            return NozzleStatus(State.OFFLINE, error="нет связи контроллера с ТРК", raw=ns.raw)
        ns.state = {"1": State.AUTHORIZED, "3": State.FUELING, "4": State.STOPPED, "7": State.STOPPED,
                    "8": State.BMU_PRESET, "9": State.BMU_PRESET}.get(c2, State.ERROR)
        if c2 == "5":
            ns.state = State.CALLING if ns.nozzle_up else State.IDLE
        if self.mode == "auto" and addr in self.presets:
            self._detect_mode(addr, reported, c2)
        ns.volume, ns.remaining = self._dispensed(addr, reported, c2)
        if ns.state in (State.FUELING, State.STOPPED):
            ns.amount = money(ns.volume * price, self.money_dec)
        self.last[addr] = ns
        return ns

    # ---------- управление ----------

    def set_price(self, addr: int, price: Decimal) -> None:
        """В Искре цена передаётся вместе с дозой; отдельной команды нет."""

    def preset(self, addr: int, kind: PresetKind, value: Decimal, price: Decimal) -> None:
        p = digits(price, 6, self.price_dec)
        if kind == PresetKind.VOLUME:
            ans = self.command(addr, "1", "доза в литрах", price=p, volume=dose_digits(value, 6, self.vol_dec, "л"))
        elif kind == PresetKind.MONEY:
            ans = self.command(addr, "D", "доза в рублях", price=p,
                               volume=dose_digits(value, 6, self.money_dec, "₽"))
        else:
            ans = self.command(addr, "9", "доза до полного бака", price=p,
                               volume=dose_digits(value or 0, 6, self.vol_dec, "л"))
        self.presets[addr] = (kind, from_digits(ans.volume, self.vol_dec))
        self._start_if_lifted(addr)

    def _start_if_lifted(self, addr: int) -> None:
        """Доза задана на уже снятый кран: колонка встаёт в «готовность» (1) и ждёт «Пуск» (`5`) — поэтому после дозы
        сразу `5` (журнал настоящей Искры 13.11.2026: 40 с в состоянии 1 с поднятым краном, команды `5` не было).
        Кран снимут позже — колонка стартует сама, команда не нужна. Отказ колонки на `5` (02 — уже сама перешла
        в налив, или не готова) заказ не отменяет: налив пойдёт после перевеса крана."""
        ns = self.poll(addr)
        if ns.state != State.AUTHORIZED or not ns.nozzle_up:
            return
        try:
            self.command(addr, "5", "пуск")
        except Rejected:
            pass

    def authorize(self, addr: int) -> None:
        """Пуск: разрешить дозу с БМУ, долив, старт без повторного снятия крана."""
        self.command(addr, "5", "пуск")

    resume = authorize
    start = authorize

    def stop(self, addr: int) -> None:
        self.command(addr, "6", "останов")

    def cancel(self, addr: int) -> None:
        self.command(addr, "7", "сброс")
        self.presets.pop(addr, None)
        self._seen.pop(addr, None)

    def finish(self, addr: int) -> FillResult:
        ns = self.poll(addr)
        if ns.state in (State.FUELING, State.AUTHORIZED):
            raise Rejected("Налив ещё не закончен", "02")
        price = ns.price or Decimal(0)
        res = FillResult(ns.volume, money(ns.volume * price, self.money_dec), price)
        if ns.state in (State.STOPPED, State.BMU_PRESET):
            self.command(addr, "7", "сброс")
        self.presets.pop(addr, None)
        self._seen.pop(addr, None)
        return res

    def totals(self, addr: int) -> Totals:
        ans = self.exchange(Frame(addr, "3", code="18"))
        hexval = ans.price[4:6] + ans.volume
        try:
            val = int(hexval, 16)
        except ValueError:
            raise ProtocolError(f"Неверный суммарник: {hexval}")
        return Totals(Decimal(val).scaleb(-self.counter_dec), None, ans.price[:1].upper() == "E")
