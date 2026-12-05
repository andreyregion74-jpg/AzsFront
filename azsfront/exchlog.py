"""Подробный журнал обмена для разбора неполадок (включается в «Параметры системы → Управление»). Без Qt.

Один общий журнал на программу: кадры линий ТРК (туда/обратно, с временем), команды и ответы драйвера кассы,
ключевые события продажи. Файл `azsfront.log` в папке `logs` рядом с `config.json`, при 5 МБ переходит в
`azsfront.log.1` … (хранится 6 файлов — не больше ~30 МБ). Пока журнал выключен, вызовы ничего не делают.
Пароли и ключи в журнал не попадают (`mask`)."""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 5
LOG_NAME = "azsfront.log"
SECRET = re.compile(r"pass|pwd|token|secret|key|пароль", re.IGNORECASE)
MASK = "***"


def mask(value):
    """Копия данных, где значения секретных полей (пароль, токен, ключ) заменены на «***»."""
    if isinstance(value, dict):
        return {k: (MASK if isinstance(k, str) and SECRET.search(k) and v not in (None, "") else mask(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v) for v in value]
    return value


class ExchangeLog:
    def __init__(self, folder: str | Path, max_bytes: int = MAX_BYTES, backups: int = BACKUPS):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / LOG_NAME
        self._lock = threading.Lock()
        self._logger = logging.getLogger(f"azsfront.exchange.{id(self)}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self._handler = RotatingFileHandler(self.path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
        self._handler.setFormatter(logging.Formatter("%(message)s"))
        self._logger.addHandler(self._handler)

    def write(self, channel: str, text: str) -> None:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        with self._lock:
            self._logger.info(f"{stamp} {channel:<8} {text}")

    def frame(self, line: str, direction: str, data: bytes) -> None:
        """Кадр линии ТРК: направление «->» (мы колонке) или «<-» (колонка нам), байты в шестнадцатеричном виде."""
        self.write("ТРК", f"{line}: {direction} {data.hex(' ').upper()}")

    def close(self) -> None:
        with self._lock:
            self._logger.removeHandler(self._handler)
            self._handler.close()


_current: ExchangeLog | None = None


def configure(folder: str | Path | None) -> ExchangeLog | None:
    """Включить журнал в папке (или выключить, если `folder` — None). Прошлый журнал закрывается."""
    global _current
    old, _current = _current, None
    if old is not None:
        old.close()
    if folder is not None:
        try:
            _current = ExchangeLog(folder)
        except OSError:
            _current = None            # папку не создать — программа работает без журнала
    return _current


def current() -> ExchangeLog | None:
    return _current


def log(channel: str, text: str) -> None:
    """Запись в общий журнал; журнал выключен или сбойнул — ничего (обмен из-за него не прерывается)."""
    cur = _current
    if cur is not None:
        try:
            cur.write(channel, text)
        except Exception:  # noqa: BLE001
            pass


def log_frame(line: str, direction: str, data: bytes) -> None:
    cur = _current
    if cur is not None:
        try:
            cur.frame(line, direction, data)
        except Exception:  # noqa: BLE001
            pass
