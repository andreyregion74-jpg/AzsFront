"""Каналы связи с ТРК: COM-порт (USB–RS-485), TCP (Ethernet-преобразователи RS-485), виртуальная линия к имитатору."""

from __future__ import annotations

import socket
import threading
import time
from typing import Callable

from .protocols.common import LineSettings, ProtocolError


class Transport:
    """Байтовый канал. Методы вызываются из одного потока опроса линии (lock — на случай ручных команд)."""

    def __init__(self):
        self.lock = threading.RLock()
        self.log: Callable[[str, bytes], None] | None = None   # журнал обмена: ("->"/"<-", байты)

    def open(self) -> None: ...
    def close(self) -> None: ...
    def write(self, data: bytes) -> None: ...
    def read(self, n: int, timeout: float) -> bytes: ...
    def flush_input(self) -> None: ...

    def _log(self, direction: str, data: bytes) -> None:
        if self.log and data:
            self.log(direction, data)


class SerialTransport(Transport):
    def __init__(self, s: LineSettings):
        super().__init__()
        self.s = s
        self.port = None

    def open(self) -> None:
        import serial  # pyserial
        parity = {"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN, "O": serial.PARITY_ODD,
                  "S": serial.PARITY_SPACE, "M": serial.PARITY_MARK}[self.s.parity.upper()]
        stop = {1: serial.STOPBITS_ONE, 2: serial.STOPBITS_TWO}[self.s.stopbits]
        size = {7: serial.SEVENBITS, 8: serial.EIGHTBITS}[self.s.bytesize]
        self.port = serial.Serial(self.s.port, self.s.baudrate, bytesize=size, parity=parity, stopbits=stop,
                                  timeout=0.02, write_timeout=1)

    def close(self) -> None:
        if self.port:
            self.port.close()
            self.port = None

    def write(self, data: bytes) -> None:
        self._log("->", data)
        self.port.write(data)
        self.port.flush()

    def read(self, n: int, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        buf = b""
        while len(buf) < n and time.monotonic() < deadline:
            buf += self.port.read(n - len(buf))
        self._log("<-", buf)
        return buf

    def flush_input(self) -> None:
        self.port.reset_input_buffer()


class TcpTransport(Transport):
    """Ethernet-преобразователь RS-485 (MOXA NPort, USR-TCP232 и т. п.) в режиме TCP-сервера."""

    def __init__(self, host: str, port: int):
        super().__init__()
        self.addr = (host, port)
        self.sock: socket.socket | None = None

    def open(self) -> None:
        self.sock = socket.create_connection(self.addr, timeout=3)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def close(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None

    def write(self, data: bytes) -> None:
        self._log("->", data)
        self.sock.sendall(data)

    def read(self, n: int, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        buf = b""
        while len(buf) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self.sock.settimeout(left)
            try:
                chunk = self.sock.recv(n - len(buf))
            except socket.timeout:
                break
            if not chunk:
                raise ProtocolError("Соединение с преобразователем закрыто")
            buf += chunk
        self._log("<-", buf)
        return buf

    def flush_input(self) -> None:
        self.sock.setblocking(False)
        try:
            while self.sock.recv(4096):
                pass
        except (BlockingIOError, OSError):
            pass
        finally:
            self.sock.setblocking(True)


class LoopTransport(Transport):
    """Виртуальная линия: запрос сразу обрабатывает имитатор колонки (для разработки, тестов и показа)."""

    def __init__(self, handler: Callable[[bytes], bytes]):
        super().__init__()
        self.handler = handler
        self.buf = b""

    def write(self, data: bytes) -> None:
        self._log("->", data)
        self.buf += self.handler(data)

    def read(self, n: int, timeout: float) -> bytes:
        out, self.buf = self.buf[:n], self.buf[n:]
        self._log("<-", out)
        return out

    def flush_input(self) -> None:
        self.buf = b""


def make_transport(s: LineSettings, emulator_handler: Callable[[bytes], bytes] | None = None) -> Transport:
    if s.port.lower() == "emulator":
        if emulator_handler is None:
            raise ValueError("Для виртуальной линии нужен имитатор")
        return LoopTransport(emulator_handler)
    if s.port.lower().startswith("tcp://"):
        host, port = s.port[6:].rsplit(":", 1)
        return TcpTransport(host, int(port))
    return SerialTransport(s)
