"""Уровнемер Veeder-Root TLS (консоли TLS-300/350/450 и совместимые) по последовательному интерфейсу. Без Qt.

Обмен — «компьютерный» формат команд: запрос  SOH «i201» TT  (TT — номер резервуара консоли, 00 — все),
ответ  SOH «i201» TT  ГГММДДЧЧмм  {блок резервуара}…  «&&» CCCC ETX.

Блок резервуара: TT (номер) · p (код продукта) · ssss (биты состояния, hex) · NN (число полей, hex) · NN полей
по 8 hex-цифр (число IEEE-754 одинарной точности): объём, объём с поправкой на температуру, свободный объём,
уровень продукта, уровень воды, температура, объём воды.

CCCC — контрольная сумма: 16-битная сумма всех байт от SOH до «&&» включительно плюс CCCC даёт 0.
Ответ «9999FF1B» — консоль не знает команду.

Единицы — как настроены в консоли: метрические (литры, мм, °C) или американские (галлоны, дюймы, °F);
во втором случае показания переводятся в метрические (настройка `units: "us"`)."""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from ..protocols.common import LineSettings, ProtocolError
from ..transport import Transport, make_transport
from .base import DEFAULT_POLL_S, LevelGauge, TankReading

SOH, ETX = b"\x01", b"\x03"
UNSUPPORTED = b"9999FF1B"
FIELDS = ("volume", "tc_volume", "ullage", "height", "water", "temperature", "water_volume")

# состояние резервуара (ssss)
ST_DELIVERY = 0x0001        # идёт приём топлива
ST_LEAK_TEST = 0x0002       # идёт тест на утечку
ST_INVALID_HEIGHT = 0x0004  # тревога консоли: уровень вне допустимого

GALLON_L = Decimal("3.785411784")
INCH_MM = Decimal("25.4")
_L, _MM, _T = Decimal("0.1"), Decimal("0.1"), Decimal("0.01")


class VeederRootError(ProtocolError):
    """Ответ консоли не разобран или не прошёл проверку."""


@dataclass
class TankData:
    tank: int
    product: str
    status: int
    values: dict[str, float]


def checksum(message: bytes) -> bytes:
    """Контрольная сумма для сообщения (от SOH до «&&» включительно): 4 hex-цифры."""
    return f"{(-sum(message)) & 0xFFFF:04X}".encode("ascii")


def command(code: str, tank: int = 0) -> bytes:
    """Запрос в компьютерном формате: SOH + код + номер резервуара (00 — все)."""
    return SOH + f"{code}{tank:02d}".encode("ascii")


def hex_float(text: str) -> float:
    try:
        return struct.unpack(">f", bytes.fromhex(text))[0]
    except ValueError as e:
        raise VeederRootError(f"не число: {text!r}") from e


def float_hex(value: float) -> str:
    return struct.pack(">f", value).hex().upper()


def parse_i201(frame: bytes, tank: int = 0) -> tuple[datetime | None, list[TankData]]:
    """Разобрать ответ на i201: время консоли и блоки резервуаров. Ошибка формата или суммы — VeederRootError."""
    if UNSUPPORTED in frame:
        raise VeederRootError("консоль не поддерживает команду i201")
    if not frame.startswith(SOH) or not frame.endswith(ETX):
        raise VeederRootError("ответ без SOH/ETX")
    body = frame[:-1]
    if len(body) < 7 or body[-6:-4] != b"&&":
        raise VeederRootError("нет контрольной суммы")
    if checksum(body[:-4]) != body[-4:].upper():
        raise VeederRootError("неверная контрольная сумма")
    head = command("i201", tank)
    if not body.startswith(head):
        raise VeederRootError("ответ не на i201")
    try:
        data = body[len(head):-6].decode("ascii")
    except UnicodeDecodeError as e:
        raise VeederRootError("в ответе не ASCII") from e
    if len(data) < 10:
        raise VeederRootError("нет времени консоли")
    try:
        at = datetime(2000 + int(data[0:2]), int(data[2:4]), int(data[4:6]), int(data[6:8]), int(data[8:10]))
    except ValueError:
        at = None
    pos, tanks = 10, []
    while pos < len(data):
        if len(data) - pos < 9:
            raise VeederRootError("обрезанный блок резервуара")
        try:
            number, status, count = int(data[pos:pos + 2]), int(data[pos + 3:pos + 7], 16), int(data[pos + 7:pos + 9], 16)
        except ValueError as e:
            raise VeederRootError("испорченный заголовок блока резервуара") from e
        product = data[pos + 2]
        pos += 9
        if len(data) - pos < count * 8:
            raise VeederRootError(f"резервуар {number}: не хватает полей")
        raw = [hex_float(data[pos + i * 8:pos + i * 8 + 8]) for i in range(count)]
        pos += count * 8
        tanks.append(TankData(number, product, status, dict(zip(FIELDS, raw))))
    return at, tanks


def build_i201(tanks: list[TankData], at: datetime, tank: int = 0) -> bytes:
    """Ответ консоли на i201 (для имитатора и тестов)."""
    parts = [at.strftime("%y%m%d%H%M")]
    for t in tanks:
        vals = [t.values.get(k, 0.0) for k in FIELDS]
        parts.append(f"{t.tank:02d}{t.product}{t.status:04X}{len(vals):02X}" + "".join(float_hex(v) for v in vals))
    message = command("i201", tank) + "".join(parts).encode("ascii") + b"&&"
    return message + checksum(message) + ETX


def _dec(value: float, step: Decimal) -> Decimal:
    return Decimal(repr(value)).quantize(step, ROUND_HALF_UP)


def to_reading(t: TankData, tank: int, at: datetime, units: str = "metric") -> TankReading:
    """Блок резервуара консоли → показание резервуара АЗС (номер резервуара — из настройки, не из консоли)."""
    v = t.values
    vol_k, len_k = (GALLON_L, INCH_MM) if units == "us" else (Decimal(1), Decimal(1))

    def num(key: str, k: Decimal, step: Decimal) -> Decimal | None:
        return (_dec(v[key], Decimal("0.000001")) * k).quantize(step, ROUND_HALF_UP) if key in v else None

    temp = None
    if "temperature" in v:
        temp = _dec(v["temperature"], Decimal("0.000001"))
        if units == "us":
            temp = (temp - 32) * 5 / 9
        temp = temp.quantize(_T, ROUND_HALF_UP)
    notes = []
    if t.status & ST_DELIVERY:
        notes.append("идёт приём топлива")
    if t.status & ST_LEAK_TEST:
        notes.append("идёт тест на утечку")
    if t.status & ST_INVALID_HEIGHT:
        notes.append("тревога консоли: уровень вне допустимого")
    return TankReading(tank=tank, at=at, text="; ".join(notes),
                       level_mm=num("height", len_k, _MM), volume_l=num("volume", vol_k, _L),
                       water_mm=num("water", len_k, _MM), water_l=num("water_volume", vol_k, _L),
                       temperature=temp)


class VeederRootGauge(LevelGauge):
    """Опрос консоли TLS командой i201 (все резервуары одним запросом).

    Настройка уровнемера (config.json, `levelgauges[]`): type = "veeder_root", port (COMn или tcp://ip:порт),
    baudrate/bytesize/parity/stopbits — как в консоли, timeout — ожидание ответа, с; units — metric | us;
    tanks = [{"tank": резервуар АЗС, "probe": номер резервуара в консоли}]."""

    def __init__(self, cfg: dict, transport: Transport | None = None):
        self.name = str(cfg.get("name") or "Veeder-Root")
        self.poll_s = float(cfg.get("poll_s") or DEFAULT_POLL_S)
        self.units = "us" if cfg.get("units") == "us" else "metric"
        self.map = {int(t.get("probe", t["tank"])): int(t["tank"]) for t in cfg.get("tanks") or []}
        self.tanks = list(self.map.values())
        self.timeout = float(cfg.get("timeout") or 2.0)
        self.settings = LineSettings(protocol="veeder_root", port=str(cfg.get("port") or "COM1"),
                                     baudrate=int(cfg.get("baudrate") or 9600), bytesize=int(cfg.get("bytesize") or 8),
                                     parity=str(cfg.get("parity") or "N"), stopbits=int(cfg.get("stopbits") or 1),
                                     timeout=self.timeout)
        self.transport = transport
        self._own = transport is None

    def open(self) -> None:
        if self.transport is None:
            self.transport = make_transport(self.settings, VeederRootEmulator(sorted(self.map)).handle)
        self.transport.open()

    def close(self) -> None:
        if self.transport is not None:
            try:
                self.transport.close()
            finally:
                if self._own:
                    self.transport = None

    def _frame(self) -> bytes:
        """Прочитать ответ до ETX (или до тайм-аута)."""
        deadline = time.monotonic() + self.timeout
        buf = b""
        while time.monotonic() < deadline:
            chunk = self.transport.read(1, max(deadline - time.monotonic(), 0.0))
            if not chunk:
                continue
            buf += chunk
            if chunk == ETX:
                return buf
        raise VeederRootError("нет ответа консоли" if not buf else "ответ консоли оборван")

    def read(self) -> list[TankReading]:
        t = self.transport
        with t.lock:
            t.flush_input()
            t.write(command("i201", 0))
            _, data = parse_i201(self._frame(), 0)
        now = datetime.now()
        got = {d.tank: d for d in data}
        out = []
        for probe, tank in self.map.items():
            d = got.get(probe)
            if d is None:
                out.append(TankReading(tank=tank, at=now, ok=False, text=f"консоль не знает резервуар {probe}"))
            else:
                out.append(to_reading(d, tank, now, self.units))
        return out


class VeederRootEmulator:
    """Имитатор консоли TLS для демо и тестов: отвечает на i201, уровень медленно падает (идут продажи)."""

    def __init__(self, probes: list[int], volume_l: float = 12000.0):
        self.tanks = {p: TankData(p, str(p % 10), 0, {
            "volume": volume_l - 900 * i, "tc_volume": volume_l - 900 * i - 15, "ullage": 20000 - volume_l + 900 * i,
            "height": 1450.0 - 80 * i, "water": 6.0, "temperature": 11.5 + i, "water_volume": 18.0})
            for i, p in enumerate(probes)}
        self.requests: list[bytes] = []

    def handle(self, data: bytes) -> bytes:
        self.requests.append(data)
        req = data.strip(b"\r\n")
        if not req.startswith(SOH + b"i201") or len(req) < 7:
            return SOH + UNSUPPORTED + ETX
        try:
            tank = int(req[5:7])
        except ValueError:
            return SOH + UNSUPPORTED + ETX
        for t in self.tanks.values():
            t.values["volume"] = max(t.values["volume"] - 0.5, 0.0)
            t.values["height"] = max(t.values["height"] - 0.05, 0.0)
        tanks = [t for n, t in sorted(self.tanks.items()) if tank in (0, n)]
        return build_i201(tanks, datetime.now(), tank)
