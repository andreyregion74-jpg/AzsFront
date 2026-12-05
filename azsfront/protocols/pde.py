"""Протокол колонок Tatsuno с электроникой PDE (стандартный режим, P12=0) — проверен
на живых колонках.

Линия 9600 7E. Кадр: SYN SYN <адрес> + управляющий байт (ENQ/ACK/NAK/CAN)
или STX <ASCII-текст> ETX HI LO, где S = сумма байтов STX..ETX, HI = S >> 8, LO = S & 0x7F.
Адрес = 0x20 + номер ТРК.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal

from ..transport import Transport
from .common import (FillResult, LineSettings, NozzleStatus, PresetKind, ProtocolError, Rejected, State, Totals,
                     digits, from_digits, money)

SYN, STX, ETX = 0x16, 0x02, 0x03
ENQ, ACK, NAK, CAN = 0x05, 0x06, 0x15, 0x18
ADDR_BASE = 0x20
CTRL_NAMES = {ENQ: "ENQ", ACK: "ACK", NAK: "NAK", CAN: "CAN"}


def checksum(body: bytes) -> bytes:
    """body — от STX до ETX включительно."""
    s = sum(body)
    return bytes([(s >> 8) & 0x7F, s & 0x7F])


def encode_ctrl(trk: int, ctrl: int) -> bytes:
    return bytes([SYN, SYN, ADDR_BASE + trk, ctrl])


def encode(trk: int, text: str) -> bytes:
    body = bytes([STX]) + text.encode("ascii") + bytes([ETX])
    return bytes([SYN, SYN, ADDR_BASE + trk]) + body + checksum(body)


@dataclass
class Frame:
    trk: int
    ctrl: int | None = None     # ENQ/ACK/NAK/CAN, либо None для кадра с текстом
    text: str = ""

    def __str__(self) -> str:
        return f"ТРК{self.trk} " + (CTRL_NAMES.get(self.ctrl, f"{self.ctrl:02X}") if self.ctrl is not None
                                     else self.text)


def split(buf: bytearray) -> tuple[list[tuple[bytes, Frame | None, str]], bytearray]:
    """Режет буфер на кадры. -> ([(сырые байты, кадр или None, ошибка)], остаток)."""
    out = []
    while True:
        i = buf.find(bytes([SYN, SYN]))
        if i < 0:
            if buf[-1:] == bytes([SYN]):
                buf = buf[-1:]
            else:
                if buf:
                    out.append((bytes(buf), None, "мусор вне кадра"))
                buf = bytearray()
            return out, buf
        if i > 0:
            out.append((bytes(buf[:i]), None, "мусор вне кадра"))
            del buf[:i]
        if len(buf) < 4:
            return out, buf
        trk = buf[2] - ADDR_BASE
        if buf[3] != STX:
            out.append((bytes(buf[:4]), Frame(trk, buf[3]), ""))
            del buf[:4]
            continue
        j = buf.find(bytes([ETX]), 4)
        if j < 0:
            if len(buf) > 120:
                out.append((bytes(buf[:4]), None, "нет ETX"))
                del buf[:4]
                continue
            return out, buf
        if len(buf) < j + 3:
            return out, buf
        raw = bytes(buf[:j + 3])
        del buf[:j + 3]
        body = raw[3:j + 1]
        want = checksum(body)
        text = body[1:-1].decode("ascii", "replace")
        if raw[-2:] != want:
            out.append((raw, Frame(trk, None, text), f"КС: ждали {want.hex(' ').upper()}, пришло "
                                                       f"{raw[-2:].hex(' ').upper()}"))
        else:
            out.append((raw, Frame(trk, None, text), ""))


def decode(raw: bytes) -> Frame:
    frames, rest = split(bytearray(raw))
    if len(frames) != 1 or rest or frames[0][2]:
        raise ProtocolError(f"не кадр PDE: {raw.hex(' ')}")
    return frames[0][1]


# ======================================================================================================================
# Драйвер для AzsFront
# ======================================================================================================================

ROUNDING = {"down": ROUND_DOWN, "up": ROUND_UP, "half": ROUND_HALF_UP}


def split_addr(addr: int) -> tuple[int, int]:
    """Адрес рукава в config.json = сторона × 10 + рукав: 11 — сторона 1 рукав 1, 32 — сторона 3 рукав 2."""
    side, hose = divmod(int(addr), 10)
    if side < 1 or hose < 1:
        raise ValueError(f"PDE: адрес рукава {addr} — нужно «сторона×10 + рукав» (11, 12, 21 …)")
    return side, hose


@dataclass
class _Side:
    """Что известно о стороне ТРК из её сообщений."""
    online: bool = False
    status: str = ""            # S из s11SN: 0 блок, 1 ожидание, 2 кран снят, 3 доза принята, 4 отпуск окончен
    hose_up: int = 0            # N из s11SN
    trans: int | None = None    # номер транзакции из d
    d_hose: int = 0
    amount: Decimal = Decimal(0)
    volume: Decimal = Decimal(0)
    price: Decimal = Decimal(0)
    error: str = "00"
    preset_hose: int = 0        # рукав, на который задана наша доза
    wait_zero: bool = False     # после A колонка может прислать d со старыми цифрами — ждём нулевой
    started: bool = False       # C1 при первом контакте отправлен
    totals: dict = field(default_factory=dict)


class Pde:
    """Колонки Tatsuno с электроникой PDE (стандартный P12=0 и расширенный P12=1 протокол).

    Протокол проверен на живых колонках и на стенде.
    Колонка говорит только в ответ на опрос ENQ, поэтому состояние стороны копится из её сообщений.
    Настройки линии: currency_decimals — знаков цены (1 для цен от 100 ₽ в стандартном протоколе);
    extra: pde_extended — расширенный протокол; pde_fuel_codes {"11": 2, …} — код топлива рукава в колонке
    (P24, по умолчанию = номер рукава); pde_money_round down|up|half — перевод рублёвой дозы в литры
    (колонке задаётся только объём); pde_full_limit — литры дозы «до полного бака».
    Долива командой колонки в PDE нет : недолив закрывается, остаток — новым заказом.
    """

    name = "PDE (Tatsuno)"
    volume_step = Decimal("0.01")
    supports_resume = False

    def __init__(self, transport: Transport, settings: LineSettings):
        self.t = transport
        self.s = settings
        ex = settings.extra
        self.extended = bool(ex.get("pde_extended", False))
        self.pdec = int(settings.currency_decimals)
        self.codes = {int(k): int(v) for k, v in ex.get("pde_fuel_codes", {}).items()}
        self.round = ROUNDING.get(str(ex.get("pde_money_round", "down")), ROUND_DOWN)
        self.full_limit = Decimal(str(ex.get("pde_full_limit", "200")))
        self.accept_wait = float(ex.get("pde_accept_wait", 3.0))    # сколько ждать перехода в «доза принята»
        self.sides: dict[int, _Side] = {}
        self.notes: list[str] = []          # события для журнала (авторазблокировка и т. п.)

    @property
    def price_decimals(self) -> int:
        """Знаков цены на колонке (цена уходит с округлением HALF_UP до них)."""
        return int(self.pdec)

    # ---------- обмен ----------

    def _read_frame(self, timeout: float) -> tuple[bytes, Frame | None, str]:
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while True:
            chunk = self.t.read(1, max(deadline - time.monotonic(), 0.0))
            if not chunk:
                if buf:
                    return bytes(buf), None, "кадр оборван"
                raise ProtocolError("ТРК не отвечает")
            buf += chunk
            frames, rest = split(bytearray(buf))
            for raw, f, err in frames:
                if f is not None:
                    return raw, f, err
            buf = rest

    def _side(self, side: int) -> _Side:
        return self.sides.setdefault(side, _Side())

    def _enq(self, side: int) -> str | None:
        """Один опрос стороны: текст сообщения колонки или None (CAN — сказать нечего)."""
        for _ in range(max(1, self.s.retries)):
            self.t.flush_input()
            self.t.write(encode_ctrl(side, ENQ))
            try:
                _, f, err = self._read_frame(self.s.timeout)
            except ProtocolError:
                continue
            if f is None or f.trk != side:
                continue
            if f.ctrl == CAN:
                return None
            if f.ctrl is not None:
                continue
            if err:
                self.t.write(encode_ctrl(side, NAK))          # колонка повторит
                continue
            self.t.write(encode_ctrl(side, ACK))
            self._absorb(side, f.text)
            return f.text
        self._side(side).online = False
        raise ProtocolError(f"сторона {side}: нет ответа на опрос")

    def _drain(self, side: int, until: str = "", limit: int = 12) -> str | None:
        """Опрашивать, пока колонке есть что сказать; until — вернуть первое сообщение с этим началом."""
        for _ in range(limit):
            msg = self._enq(side)
            if msg is None:
                return None
            if until and msg.startswith(until):
                return msg
        return None

    def _send(self, side: int, text: str, what: str) -> None:
        last = ""
        for _ in range(max(1, self.s.retries)):
            self.t.flush_input()
            self.t.write(encode(side, text))
            try:
                _, f, _ = self._read_frame(self.s.timeout)
            except ProtocolError as e:
                last = str(e)
                continue
            if f is not None and f.trk == side and f.ctrl == ACK:
                return
            last = f"ответ {f}" if f else "нет ответа"
        raise ProtocolError(f"сторона {side}, «{what}» ({text}): {last}")

    def _ask(self, side: int, text: str, answer: str, what: str) -> str:
        self._send(side, text, what)
        for _ in range(3):
            msg = self._drain(side, until=answer)
            if msg:
                return msg
        raise ProtocolError(f"сторона {side}: нет ответа «{answer}» на «{what}»")

    def _absorb(self, side: int, text: str) -> None:
        sd = self._side(side)
        sd.online = True
        c = text[:1]
        if c == "s" and len(text) >= 5:
            sd.status, sd.hose_up = text[3], int(text[4]) if text[4].isdigit() else 0
        elif c == "e":
            sd.error = text[1:3]
        elif c == "x" and len(text) >= 15 and text[1].isdigit():
            sd.totals[int(text[1])] = from_digits(text[3:15], 2)
        elif c == "d":
            w_sum, w_vol, w_price = (8, 8, 6) if self.extended else (6, 6, 4)
            body = text[5:]
            if len(body) < w_sum + w_vol + w_price or not text[1:5].isdigit():
                return
            vol = from_digits(body[w_sum:w_sum + w_vol], 2)
            if sd.wait_zero and vol != 0 and sd.status != "4":
                return                          # старые цифры прошлого отпуска с новым номером транзакции
            sd.wait_zero = False
            sd.trans, sd.d_hose = int(text[1:4]), int(text[4])
            sd.volume = vol
            sd.amount = from_digits(body[:w_sum], 2)
            sd.price = from_digits(body[w_sum + w_vol:w_sum + w_vol + w_price], self.pdec)

    # ---------- состояние ----------

    def poll(self, addr: int) -> NozzleStatus:
        side, hose = split_addr(addr)
        sd = self._side(side)
        try:
            with self.t.lock:
                self._drain(side)
                if not sd.started and sd.status in ("", "0", "1", "2"):
                    self._send(side, "C1", "взять колонку на управление")     # при включении драйвера
                    sd.started = True
                    self._drain(side)
                if not sd.status:
                    self._ask(side, "S", "s", "статус")
                elif sd.status == "0" and not sd.preset_hose:
                    self._send(side, "C1", "разблокировка")     # колонка сама ушла в блок (нулевой отпуск и т. п.)
                    self.notes.append(f"сторона {side}: колонка была заблокирована — отправлена разблокировка C1")
                    self._drain(side)
                sd.started = True
        except ProtocolError as e:
            return NozzleStatus(State.OFFLINE, error=str(e))
        return self._status(sd, hose)

    def _status(self, sd: _Side, hose: int) -> NozzleStatus:
        up = sd.hose_up == hose
        ns = NozzleStatus(State.IDLE, nozzle_up=up, raw=f"s11{sd.status}{sd.hose_up} e{sd.error}")
        if sd.error not in ("00", ""):
            ns.error = f"код ошибки колонки {sd.error}"
        mine = sd.preset_hose == hose
        if sd.status == "2" and up:
            ns.state = State.CALLING
        elif sd.status == "3" and mine:
            ns.state = State.FUELING if sd.volume > 0 else State.AUTHORIZED
        elif sd.status in ("4", "0") and mine:
            ns.state = State.FINISHED
        elif sd.status == "4" and sd.d_hose == hose and not sd.preset_hose:
            ns.state = State.FINISHED           # отпуск, начатый до запуска программы
        elif sd.status == "0":
            ns.state, ns.error = State.ERROR, "колонка заблокирована"
        if ns.state in (State.FUELING, State.FINISHED, State.AUTHORIZED):
            ns.volume, ns.price = sd.volume, (sd.price or None)
            if sd.price:
                ns.amount = money(sd.volume * sd.price)
        return ns

    # ---------- управление ----------

    def set_price(self, addr: int, price: Decimal) -> None:
        """Цена уходит в колонку вместе с дозой (команда A); здесь только проверка, что она влезет."""
        self._price_digits(Decimal(price))

    def _price_digits(self, price: Decimal) -> str:
        n = 6 if self.extended else 5
        shown = 6 if self.extended else 4          # в d (и на табло) цена занимает 4 цифры стандартного протокола
        try:
            digits(price, shown, self.pdec)
            return digits(price, n, self.pdec)
        except ValueError:
            raise Rejected(f"Цена {price} не помещается в {shown} цифр с {self.pdec} знаками. Для цен от 100 ₽ "
                           f"в стандартном протоколе — 1 знак цены (currency_decimals = 1) "
                           f"или расширенный протокол колонки (P12=1)", "PRICE_FORMAT") from None

    def preset(self, addr: int, kind: PresetKind, value: Decimal, price: Decimal) -> None:
        side, hose = split_addr(addr)
        sd = self._side(side)
        value, price = Decimal(value), Decimal(price)
        if kind == PresetKind.MONEY:
            if not price:
                raise Rejected("Нет цены для пересчёта рублёвой дозы в литры")
            liters = (value / price).quantize(self.volume_step, self.round)
        elif kind == PresetKind.VOLUME:
            liters = value
        else:
            liters = value if value and value > 0 else self.full_limit
        code = self.codes.get(int(addr), hose)
        try:
            vol = digits(liters, 8 if self.extended else 6, 2)
        except ValueError:
            raise Rejected(f"Доза {liters} л не помещается в формат колонки", "DOSE_FORMAT") from None
        p = self._price_digits(price)
        text = f"A0{vol}0{p}{code}" if self.extended else f"A0{vol}{p}{code}"
        with self.t.lock:
            self._drain(side)
            if sd.status not in ("1", "2"):
                raise Rejected(f"колонка не готова к дозе (статус s11{sd.status}{sd.hose_up})", sd.status)
            if sd.status == "2" and sd.hose_up != hose:
                raise Rejected(f"на стороне снят другой рукав ({sd.hose_up})", "HOSE")
            sd.preset_hose, sd.wait_zero = hose, True
            sd.volume = sd.amount = Decimal(0)
            sd.price = price
            self._send(side, text, "доза")
            deadline = time.monotonic() + self.accept_wait
            while True:
                self._drain(side)
                if sd.status == "3":
                    return
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
            sd.preset_hose, sd.wait_zero = 0, False
        raise Rejected(f"колонка не приняла дозу (статус s11{sd.status}{sd.hose_up}). Проверьте код топлива рукава "
                       f"в колонке (P24): отправлен код {code}, настройка линии pde_fuel_codes", "NOT_ACCEPTED")

    def authorize(self, addr: int) -> None:
        raise Rejected("PDE: дозы с пульта колонки нет", "NOT_SUPPORTED")

    def start(self, addr: int) -> None:
        raise Rejected("PDE: безусловного пуска нет — налив начнётся при снятом кране", "NOT_SUPPORTED")

    def resume(self, addr: int) -> None:
        raise Rejected("PDE: долива командой колонки нет — закройте налив и задайте заказ на остаток",
                       "NOT_SUPPORTED")

    def stop(self, addr: int) -> None:
        """Останов налива — блокировка C0 («ручная блокировка»); итоги и разблокировка — в finish()."""
        side, _ = split_addr(addr)
        with self.t.lock:
            self._send(side, "C0", "останов (блокировка)")
            self._drain(side)

    def cancel(self, addr: int) -> None:
        """Снять дозу до начала налива: C0, затем C1 (блокировка → «Отмена» → разблокировка)."""
        side, _ = split_addr(addr)
        sd = self._side(side)
        with self.t.lock:
            self._send(side, "C0", "сброс дозы (блокировка)")
            self._drain(side)
            self._send(side, "C1", "разблокировка")
            self._drain(side)
        sd.preset_hose, sd.wait_zero = 0, False

    def finish(self, addr: int) -> FillResult:
        """Итоги отпуска и закрытие транзакции — D, S, затем C2 C5 C6 (и C1, если колонка в блоке)."""
        side, _ = split_addr(addr)
        sd = self._side(side)
        with self.t.lock:
            self._drain(side)
            if sd.status == "3" and sd.volume > 0:
                raise Rejected("Налив ещё не закончен", "BUSY")
            sd.wait_zero = False
            self._ask(side, "D", "d", "данные отпуска")
            self._ask(side, "S", "s", "статус")
            blocked = sd.status == "0"
            # сумму считаем сами: объём × цена (сумма колонки — с её округлением и знаками)
            res = FillResult(sd.volume, money(sd.volume * sd.price), sd.price,
                             transaction="" if sd.trans is None else str(sd.trans))
            for c in ("C2", "C5", "C6"):
                self._send(side, c, "закрытие транзакции")
                self._drain(side)
            if blocked or sd.status == "0":
                self._send(side, "C1", "разблокировка")
                self._drain(side)
            sd.preset_hose = 0
        return res

    def totals(self, addr: int) -> Totals:
        side, hose = split_addr(addr)
        with self.t.lock:
            msg = self._ask(side, f"X{hose}1", f"x{hose}", "суммарник")
        return Totals(from_digits(msg[3:15], 2))
