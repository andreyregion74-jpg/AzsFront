"""Протокол «Ливны» (ТРК «Ливенка», Промприбор; контроллеры КУП-1…КУП-14): ИРПС 4800 бод, ведомый, симплекс.

Формат проверен по полному журналу обмена с настоящими колонками:
запрос  — 'H'  ADDR  CMD  [данные ASCII]  CS  'E'
ответ   — 'A'  'H'  ADDR|0x20  CMD  STATE  [данные ASCII]  CS  'E'      (при записи — один байт 'A')
CS = (сумма всех байт от 'H' до последнего байта данных + 0x45) mod 256 (сам CS не входит, 'E' входит).
Числа — ASCII-цифры с ведущими нулями без запятой; делитель задаётся настройкой (на проверенной АЗС везде 100).
Если линия — токовая петля, передатчик слышит сам себя: перед ответом приходит эхо запроса («Учитывать эхо»).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..transport import Transport
from .common import (FillResult, LineSettings, NozzleStatus, PresetKind, ProtocolError, Rejected, State, Totals,
                     digits, from_digits, money)

HEAD, TAIL, ACK, NAK = 0x48, 0x45, 0x41, 0x42      # 'H' 'E' 'A' 'B'

# команды чтения: длина данных ответа (ASCII-цифр)
READ_LEN = {"C": 4, "D": 6, "Q": 6, "S": 8, "U": 7, "X": 2, "Y": 2}
# команды записи: длина данных запроса; ответ — один байт ACK
WRITE_LEN = {"c": 4, "d": 5, "e": 6, "s": 0, "u": 0, "x": 4, "y": 4}
# запросы чтения: без данных, кроме чтения байта памяти (адрес — 2 hex-цифры)
READ_REQ_LEN = {"C": 0, "D": 0, "Q": 0, "S": 0, "U": 0, "X": 2, "Y": 2}

CMD_NAMES = {"C": "цена", "D": "налито литров", "Q": "последняя доза", "S": "суммарник", "U": "налито рублей",
             "X": "чтение ОЗУ", "Y": "чтение EEPROM", "c": "установка цены", "d": "доза в литрах",
             "e": "доза в рублях", "s": "стоп насоса", "u": "продолжить налив / пуск", "x": "запись ОЗУ",
             "y": "запись EEPROM"}

# биты байта состояния КУП-1…14
ST_ENABLED_UP, ST_ENABLED, ST_NOZZLE_UP, ST_STOPPED, ST_NO_PULSES, ST_PUMP_ON, ST_PUMP_OFF = (
    0x40, 0x20, 0x10, 0x08, 0x04, 0x02, 0x01)
ST_FLAG80 = 0x80      # бит без названия: ставится после налива и снимается контроллером по времени

FULL_TANK_DOSE = Decimal("999.99")      # «до полного бака»: максимальная доза в 5 цифрах


def checksum(body: bytes) -> int:
    """Сумма по модулю 256 всех байт от 'H' до конца данных плюс байт 'E'."""
    return (sum(body) + TAIL) & 0xFF


def request_len(cmd: str) -> int:
    """Полная длина запроса: 5 служебных байт + данные."""
    if cmd in READ_REQ_LEN:
        return 5 + READ_REQ_LEN[cmd]
    if cmd in WRITE_LEN:
        return 5 + WRITE_LEN[cmd]
    raise ProtocolError(f"Неизвестная команда Ливны {cmd!r}")


def answer_len(cmd: str) -> int:
    """Полная длина ответа: 'A' 'H' ADDR CMD STATE ... CS 'E' для чтения; 1 байт ACK для записи."""
    if cmd in READ_LEN:
        return 7 + READ_LEN[cmd]
    if cmd in WRITE_LEN:
        return 1
    raise ProtocolError(f"Неизвестная команда Ливны {cmd!r}")


def encode_request(addr: int, cmd: str, data: str = "") -> bytes:
    if not 0 <= addr <= 0x3F:
        raise ValueError(f"Адрес КУП-1…14 — 0…63, получено {addr}")
    want = READ_REQ_LEN.get(cmd, WRITE_LEN.get(cmd))
    if want is None or len(data) != want:
        raise ValueError(f"Команда {cmd!r}: нужно {want} цифр данных, получено {len(data)}")
    body = bytes([HEAD, addr, ord(cmd)]) + data.encode("ascii")
    return body + bytes([checksum(body), TAIL])


@dataclass
class Request:
    addr: int
    cmd: str
    data: str = ""

    def encode(self) -> bytes:
        return encode_request(self.addr, self.cmd, self.data)

    @classmethod
    def decode(cls, raw: bytes) -> "Request":
        if len(raw) < 5 or raw[0] != HEAD:
            raise ProtocolError("Запрос Ливны: нет стартового байта 'H'")
        cmd = chr(raw[2])
        if len(raw) != request_len(cmd):
            raise ProtocolError(f"Запрос Ливны: длина {len(raw)}, для {cmd!r} нужна {request_len(cmd)}")
        if raw[-1] != TAIL:
            raise ProtocolError("Запрос Ливны: нет стопового байта 'E'")
        if checksum(raw[:-2]) != raw[-2]:
            raise ProtocolError("Запрос Ливны: неверная контрольная сумма")
        return cls(raw[1], cmd, raw[3:-2].decode("ascii"))


@dataclass
class Answer:
    addr: int
    cmd: str
    state: int
    data: str

    def encode(self) -> bytes:
        body = bytes([HEAD, self.addr | 0x20, ord(self.cmd), self.state]) + self.data.encode("ascii")
        return bytes([ACK]) + body + bytes([checksum(body), TAIL])

    @classmethod
    def decode(cls, raw: bytes) -> "Answer":
        """Разбор ответа чтения 'A' 'H' ADDR CMD STATE данные CS 'E'; ошибки — по коду состояния."""
        if not raw:
            raise ProtocolError("нет данных")
        if raw[0] != ACK:
            raise ProtocolError(f"неизвестный байт подтверждения 0x{raw[0]:02X}")
        if len(raw) < 7:
            raise ProtocolError("короткий ответ")
        if raw[1] != HEAD:
            raise ProtocolError("нет стартового байта 'H'")
        cmd = chr(raw[3])
        if cmd not in READ_LEN:
            raise ProtocolError(f"неверный код команды в ответе: 0x{raw[3]:02X}")
        if len(raw) != answer_len(cmd):
            raise ProtocolError(f"длина ответа {len(raw)}, нужна {answer_len(cmd)}")
        if raw[-1] != TAIL:
            raise ProtocolError("нет стопового байта 'E'")
        if checksum(raw[1:-2]) != raw[-2]:
            raise ProtocolError("неверная контрольная сумма")
        data = raw[5:-2]
        if not data.isdigit() and cmd not in ("X", "Y"):
            raise ProtocolError(f"в данных не цифры: {data!r}")
        return cls(raw[2] & 0x1F, cmd, raw[4], data.decode("ascii"))


def state_text(st: int) -> str:
    names = [(ST_FLAG80, "0x80"), (ST_ENABLED_UP, "ENABLED_FUELLING_UP"), (ST_ENABLED, "ENABLED_FUELLING"),
             (ST_NOZZLE_UP, "NOZZLE_UP"), (ST_STOPPED, "STOPPED"), (ST_NO_PULSES, "NO_PULSES"),
             (ST_PUMP_ON, "TURN_ON_PUMP"), (ST_PUMP_OFF, "TURN_OFF_PUMP")]
    return f"{st:02X} " + " ".join(n for bit, n in names if st & bit)


def fit(value, count: int, decimals: int, what: str) -> str:
    """digits() с понятным отказом: цена 180,10 ₽ не помещается в 4 цифры — молча обрезать нельзя (платим не по той цене)."""
    try:
        return digits(value, count, decimals)
    except ValueError:
        raise Rejected(f"{what} {value} не помещается в {count} цифр ({decimals} после запятой) формата «Ливны»; "
                       f"для цен от 100 ₽ нужен формат с одним знаком после запятой (livny_price_decimals = 1, "
                       f"делитель цены 10 в драйвере) — если контроллер его поддерживает", "12") from None


class Livny:
    name = "Ливны"

    def __init__(self, transport: Transport, settings: LineSettings):
        self.t = transport
        self.s = settings
        x = settings.extra
        self.echo = bool(x.get("livny_echo", True))
        self.price_dec = int(x.get("livny_price_decimals", 2))
        self.volume_dec = int(x.get("livny_volume_decimals", 2))
        self.money_dec = int(x.get("livny_money_decimals", 2))
        self.total_dec = int(x.get("livny_total_decimals", 2))
        self.presets: dict[int, tuple[PresetKind, Decimal]] = {}     # адрес -> (вид, значение) заказанной дозы
        self.started: set[int] = set()                               # доза принята колонкой (видели 0x20 / насос)
        self.prices: dict[int, Decimal] = {}
        self.last: dict[int, NozzleStatus] = {}

    @property
    def price_decimals(self) -> int:
        """Знаков цены на колонке (цена уходит с округлением HALF_UP до них)."""
        return int(self.price_dec)

    # ---------- обмен ----------

    def _read_echo(self, req: bytes) -> None:
        got = self.t.read(len(req), self.s.timeout)
        if got != req:
            raise ProtocolError("нет эха запроса" if not got else f"эхо не совпало: {got.hex()}")

    def _once(self, req: bytes, cmd: str) -> bytes:
        self.t.flush_input()
        self.t.write(req)
        if self.echo:
            self._read_echo(req)
        first = self.t.read(1, self.s.timeout)
        if not first:
            raise ProtocolError("Контроллер КУП не отвечает")
        if first[0] == NAK:
            raise ProtocolError("КУП ответил отказом (NAK)")
        if first[0] != ACK:
            raise ProtocolError(f"неизвестный байт подтверждения 0x{first[0]:02X}")
        rest = answer_len(cmd) - 1
        data = self.t.read(rest, self.s.timeout) if rest else b""
        if len(data) != rest:
            raise ProtocolError("ответ КУП оборван")
        return first + data

    def exchange(self, addr: int, cmd: str, data: str = "") -> Answer | None:
        """Запрос с повторами. Чтение -> Answer, запись -> None (получен ACK)."""
        req = encode_request(addr, cmd, data)
        last: Exception | None = None
        with self.t.lock:
            for _ in range(max(1, self.s.retries)):
                try:
                    raw = self._once(req, cmd)
                    if cmd in WRITE_LEN:
                        return None
                    ans = Answer.decode(raw)
                except ProtocolError as e:
                    last = e
                    continue
                if ans.addr != addr or ans.cmd != cmd:
                    last = ProtocolError("ответ от другого адреса или на другую команду")
                    continue
                return ans
        raise ProtocolError(f"Адрес {addr}, «{CMD_NAMES.get(cmd, cmd)}» ({cmd}): {last}")

    # ---------- состояние ----------

    def _status(self, addr: int, st: int, volume: Decimal, price: Decimal | None) -> NozzleStatus:
        up = bool(st & ST_NOZZLE_UP)
        dose = addr in self.presets
        if st & ST_PUMP_ON:
            state = State.FUELING
            self.started.add(addr)
        elif st & ST_STOPPED:
            state = State.STOPPED
        elif st & ST_ENABLED:
            state = State.AUTHORIZED
            self.started.add(addr)
        elif dose and addr in self.started:
            state = State.FINISHED            # доза выбрана (или сброшена), насос выключен, итоги ещё не забраны
        else:
            state = State.CALLING if up else State.IDLE
        ns = NozzleStatus(state, nozzle_up=up, volume=volume, price=price, raw=state_text(st),
                          overfill=bool(st & ST_NO_PULSES and st & ST_PUMP_ON))
        if st & ST_NO_PULSES and state == State.FUELING:
            ns.error = "нет импульсов датчика объёма"
        return ns

    def poll(self, addr: int) -> NozzleStatus:
        """Свободный рукав опрашиваем ценой (C), рукав с дозой — литрами (D); налитые рубли — только в налив/итоги."""
        try:
            if addr in self.presets:
                ans = self.exchange(addr, "D")
                volume, price = from_digits(ans.data, self.volume_dec), self.prices.get(addr)
            else:
                ans = self.exchange(addr, "C")
                price = from_digits(ans.data, self.price_dec)
                self.prices[addr] = price
                volume = Decimal(0)
                if ans.state & (ST_ENABLED | ST_PUMP_ON | ST_STOPPED):      # налив, о котором драйвер не знает
                    ans = self.exchange(addr, "D")
                    volume = from_digits(ans.data, self.volume_dec)
            ns = self._status(addr, ans.state, volume, price)
            if ns.state in (State.FUELING, State.STOPPED, State.FINISHED) and volume > 0:
                ns.amount = self._money(addr, volume, price)
        except ProtocolError:
            return NozzleStatus(State.OFFLINE, error="нет ответа")
        self.last[addr] = ns
        return ns

    def _money(self, addr: int, volume: Decimal, price: Decimal | None) -> Decimal:
        try:
            return from_digits(self.exchange(addr, "U").data, self.money_dec)
        except ProtocolError:
            return money(volume * (price or Decimal(0)), self.money_dec)

    # ---------- управление ----------

    def set_price(self, addr: int, price: Decimal) -> None:
        self.exchange(addr, "c", fit(price, 4, self.price_dec, "Цена"))
        self.prices[addr] = Decimal(price)

    def preset(self, addr: int, kind: PresetKind, value: Decimal, price: Decimal) -> None:
        """Цена (если изменилась) → доза → «продолжить» (пуск). Налив начнётся со снятием крана."""
        cur = self.exchange(addr, "C")
        if cur.state & (ST_PUMP_ON | ST_STOPPED):
            raise Rejected("Колонка занята: идёт налив или он остановлен", "02")
        fit(price, 4, self.price_dec, "Цена")                   # до любых записей: не помещается — ничего не отправляем
        if from_digits(cur.data, self.price_dec) != Decimal(price):
            self.set_price(addr, Decimal(price))
        if kind == PresetKind.VOLUME:
            self.exchange(addr, "d", fit(value, 5, self.volume_dec, "Доза"))
        elif kind == PresetKind.MONEY:
            self.exchange(addr, "e", fit(value, 6, self.money_dec, "Сумма дозы"))
        else:
            self.exchange(addr, "d", digits(FULL_TANK_DOSE, 5, self.volume_dec))
        self.exchange(addr, "u")
        self.presets[addr] = (kind, Decimal(value))
        self.started.discard(addr)
        self.prices[addr] = Decimal(price)

    def authorize(self, addr: int) -> None:
        """Пуск / разрешение дозы: «продолжить налив»."""
        self.exchange(addr, "u")

    resume = authorize
    start = authorize

    def stop(self, addr: int) -> None:
        self.exchange(addr, "s")

    def cancel(self, addr: int) -> None:
        self.exchange(addr, "s")
        self.presets.pop(addr, None)
        self.started.discard(addr)

    def finish(self, addr: int) -> FillResult:
        ns = self.poll(addr)
        if ns.state == State.OFFLINE:
            raise ProtocolError(ns.error)
        if ns.state in (State.FUELING, State.AUTHORIZED):
            raise Rejected("Налив ещё не закончен", "02")
        price = ns.price or self.prices.get(addr) or Decimal(0)
        amount = ns.amount if ns.amount is not None else money(ns.volume * price, self.money_dec)
        self.presets.pop(addr, None)
        self.started.discard(addr)
        try:
            self.exchange(addr, "s")        # при закрытии продажи: остановленный налив (88) -> свободен (81)
        except ProtocolError:
            pass                            # итоги уже прочитаны; рукав сбросится следующим «стоп»
        return FillResult(ns.volume, amount, price)

    def totals(self, addr: int) -> Totals:
        ans = self.exchange(addr, "S")
        return Totals(from_digits(ans.data, self.total_dec), None, True)

    def read_memory(self, addr: int, where: str, cell: int) -> int:
        """Чтение байта ОЗУ ('ram') или EEPROM ('eeprom') контроллера — для пусконаладки."""
        ans = self.exchange(addr, "X" if where == "ram" else "Y", f"{cell:02X}")
        return int(ans.data, 16)

    def write_memory(self, addr: int, where: str, cell: int, value: int) -> None:
        self.exchange(addr, "x" if where == "ram" else "y", f"{cell:02X}{value:02X}")
