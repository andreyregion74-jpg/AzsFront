"""Эмулятор купюроприёмника CCNET: байты запроса на входе, байты ответа на выходе. Для стенда, показа и тестов.

`cassette` и `returned` — где купюры «на самом деле»: с ними тесты сверяют журнал программы. Время берётся из
`clock`, поэтому тесты идут без ожиданий."""

from __future__ import annotations

import threading
import time
from typing import Callable

from . import ccnet as cc

RUBLES = {0: (1, 1), 1: (5, 1), 2: (1, 2), 3: (2, 2), 4: (5, 2), 5: (1, 3), 6: (2, 3), 7: (5, 3)}   # тип: (число, степень)
MOVE_S, INIT_S, ESCROW_S = 0.4, 2.0, 10.0
HELP = ("insert N | fake | jam | clear | cassette out/in/full | cut | link | power off/on | lose N | noescrow | escrow")


class CcnetEmulator:
    def __init__(self, clock: Callable[[], float] = time.monotonic, currency: str = "RUS"):
        self.clock = clock
        self.lock = threading.RLock()
        self.types = {i: m * 10 ** p for i, (m, p) in RUBLES.items()}
        self.table = b"".join((bytes([RUBLES[i][0]]) + currency.encode() + bytes([RUBLES[i][1]])) if i in RUBLES
                              else bytes(5) for i in range(cc.TYPES))
        self.cassette: list[int] = []
        self.returned: list[int] = []
        self.powered = self.link = True
        self.escrow = True              # False — укладывает сразу, без удержания
        self.fault = 0
        self.lose = 0                   # столько следующих ответов «потеряется»; команда при этом выполнена
        self.lose_acks = 0              # столько следующих подтверждений программы «потеряется» по дороге
        self.stacker_keeps = True       # купюра, застигнутая сбоем питания в укладчике: True — в кассету, False — наружу
        self.mask = 0
        self.state = cc.POWER_UP
        self.until = 0.0                # когда закончится текущее движение
        self.bill: int | None = None    # тип купюры внутри приёмника
        self.event: tuple[int, int] | None = None   # событие, ждущее подтверждения

    # ---------- клиент и техник ----------

    def insert(self, amount: int) -> bool:
        """Вставить купюру; False — приёмник её не берёт."""
        with self.lock:
            self._tick()
            if not self.powered or self.fault or self.event or self.state != cc.IDLE:
                return False
            self.bill = next(i for i, v in self.types.items() if v == amount)
            self._go(cc.ACCEPTING, MOVE_S)
            return True

    def command(self, line: str) -> None:
        """Команда стенда (`HELP`); неизвестная — ValueError."""
        w = line.split()
        with self.lock:
            self._tick()
            if len(w) == 2 and w[0] == "insert" and w[1].isdigit() and int(w[1]) in self.types.values():
                if not self.insert(int(w[1])):
                    raise ValueError("приёмник сейчас не берёт купюры")
            elif w == ["fake"]:
                if self.state == cc.IDLE and self.powered and not self.fault:
                    self.event = (cc.REJECTING, 0x66)
            elif w == ["jam"]:
                self.fault = cc.JAM
            elif w == ["clear"] or w == ["cassette", "in"]:
                self.fault = 0
            elif w == ["cassette", "out"]:
                self.fault = cc.CASSETTE_OUT
            elif w == ["cassette", "full"]:
                self.fault = cc.FULL
            elif w in (["cut"], ["link"]):
                self.link = w == ["link"]
            elif w == ["power", "off"]:
                self.powered = False
            elif w == ["power", "on"]:
                if not self.powered:
                    self._power_on()
            elif len(w) == 2 and w[0] == "lose" and w[1].isdigit():
                self.lose = int(w[1])
            elif w in (["noescrow"], ["escrow"]):
                self.escrow = w == ["escrow"]
            else:
                raise ValueError(f"неизвестная команда «{line}»; есть: {HELP}")

    def _power_on(self) -> None:
        self.powered, self.event, self.mask = True, None, 0
        if self.bill is None:
            self.state = cc.POWER_UP
        else:
            self.state = cc.POWER_UP_STACKER if self.state == cc.STACKING else cc.POWER_UP_VALIDATOR

    # ---------- механика ----------

    def _go(self, state: int, seconds: float) -> None:
        self.state, self.until = state, self.clock() + seconds

    def _rest(self) -> None:
        self.state = cc.IDLE if self.mask else cc.DISABLED

    def _tick(self) -> None:
        if not self.powered or self.fault:
            return
        while self.event is None and self.clock() >= self.until:
            if self.state == cc.ACCEPTING:
                if not self.mask >> self.bill & 1:
                    self.returned.append(self.types[self.bill])
                    self.bill, self.event = None, (cc.REJECTING, 0x68)
                    self._rest()
                elif self.escrow:
                    self._go(cc.ESCROW, ESCROW_S)
                else:
                    self._go(cc.STACKING, MOVE_S)
                if self.state != cc.STACKING:
                    return
            elif self.state == cc.ESCROW:
                self._go(cc.RETURNING, MOVE_S)
            elif self.state in (cc.STACKING, cc.RETURNING):
                stacked = self.state == cc.STACKING
                (self.cassette if stacked else self.returned).append(self.types[self.bill])
                self.event = (cc.STACKED if stacked else cc.RETURNED, self.bill)
                self.bill = None
                self._rest()
            elif self.state == cc.INITIALIZE:
                self._rest()
            else:
                return

    def _reset(self) -> None:
        """Сброс: купюра из укладчика уходит в кассету, из приёмника — клиенту; ждавшее событие пропадает."""
        self.event, self.mask = None, 0
        if self.bill is not None:
            if self.state == cc.POWER_UP_STACKER and not self.stacker_keeps:
                self.returned.append(self.types[self.bill])     # выпала без события: программа о ней не узнает
            elif self.state in (cc.STACKING, cc.POWER_UP_STACKER):
                self.cassette.append(self.types[self.bill])
            else:
                self.returned.append(self.types[self.bill])
                self.event = (cc.RETURNED, self.bill)
            self.bill = None
        self._go(cc.INITIALIZE, INIT_S)

    # ---------- обмен ----------

    def handle(self, raw: bytes) -> bytes:
        with self.lock:
            if not self.powered or not self.link:
                return b""
            self._tick()
            try:
                data = cc.unframe(raw)
            except cc.AcceptorError:
                return cc.frame(bytes([cc.NAK]))
            if data == bytes([cc.ACK]):
                if self.lose_acks:
                    self.lose_acks -= 1
                    return b""
                self.event = None if self._told else self.event
                self._told = False
                return b""
            self._told = False
            answer = self._answer(data)
            if self.lose:
                self.lose -= 1
                self._told = False
                return b""
            return cc.frame(answer)

    _told = False                       # событие отдано программе и ждёт её подтверждения

    def _answer(self, data: bytes) -> bytes:
        code, ok, illegal = data[0], bytes([cc.ACK]), bytes([cc.ILLEGAL])
        if code == cc.POLL:
            if self.fault:
                return bytes([self.fault])
            if self.event:
                self._told = True
                return bytes(self.event)
            return bytes([self.state, self.bill]) if self.state == cc.ESCROW else bytes([self.state])
        if code == cc.RESET:
            self._reset()
            return ok
        if code == cc.ENABLE and len(data) == 7:
            if self.state in (cc.POWER_UP, cc.POWER_UP_STACKER, cc.POWER_UP_VALIDATOR, cc.INITIALIZE):
                return illegal
            self.mask = int.from_bytes(data[1:4], "big")
            if self.state in (cc.IDLE, cc.DISABLED):
                self._rest()
            return ok
        if code in (cc.STACK, cc.RETURN):
            if self.state != cc.ESCROW or self.fault:
                return illegal
            self._go(cc.STACKING if code == cc.STACK else cc.RETURNING, MOVE_S)
            return ok
        if code == cc.BILL_TABLE:
            return self.table
        if code == cc.IDENTIFY:
            return b"EMUL-RU0001".ljust(15) + b"EMUL00000001" + bytes(7)
        if code == cc.GET_STATUS:
            return self.mask.to_bytes(3, "big") * 2
        return illegal
