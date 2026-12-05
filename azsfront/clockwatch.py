"""Защита от перевода системного времени (мягкий режим): обнаружить, записать, показать — ничего не блокируется. Без Qt.

Два способа:
 1. Между запусками: в базе хранится последнее время, которое видела программа (`last_seen`); при запуске часы раньше
    этой отметки — время переводили назад.
 2. Пока программа работает: разность «часы Windows − секундомер» (`time.monotonic`, его перевести нельзя) постоянно
    одна и та же; скачок — время переводили (назад или вперёд).
Сравнивается время в секундах от эпохи (UTC): перевод на летнее/зимнее время и смена часового пояса тревоги не дают.
Допуск (`tolerance`) — минута: синхронизация времени по сети его не превышает.

Каждое обнаружение — запись в таблице `clock_events`; она привязывается к открытой смене (нет смены — к следующей
открытой) и попадает надписью в сменный отчёт. Остальное делает окно программы (сообщение, журнал пользователей)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

TOLERANCE_S = 60
SAVE_EVERY_S = 30

BACK, JUMP_BACK, JUMP_FORWARD = "back", "jump_back", "jump_forward"
KIND_TEXT = {BACK: "время оказалось раньше последнего запуска программы",
             JUMP_BACK: "время переведено назад", JUMP_FORWARD: "время переведено вперёд"}


@dataclass(frozen=True)
class ClockEvent:
    id: int
    detected_at: str        # часы ПК в момент обнаружения (как они показывали)
    kind: str
    delta_s: int            # на сколько секунд
    before_at: str          # какое время ожидалось
    after_at: str           # какое время показали часы
    user: str
    shift_id: int | None

    @property
    def text(self) -> str:
        return KIND_TEXT.get(self.kind, self.kind)

    @property
    def span(self) -> str:
        return fmt_delta(self.delta_s)

    @property
    def message(self) -> str:
        """Для сообщения оператору: что произошло, на сколько и кто был вошёл."""
        who = f", вошёл: {self.user}" if self.user else ""
        return (f"Системное время изменено: {self.text} на {self.span} ({self.before_at} → {self.after_at}){who}. "
                f"Записано в журнал и в сменный отчёт")


def fmt_delta(seconds: int | float) -> str:
    """«3 ч 12 мин», «45 мин», «40 с»; суточные — «2 сут 1 ч»."""
    s = int(abs(seconds))
    d, rest = divmod(s, 86400)
    h, rest = divmod(rest, 3600)
    m, sec = divmod(rest, 60)
    parts = [f"{d} сут" if d else "", f"{h} ч" if h else "", f"{m} мин" if m else ""]
    out = " ".join(p for p in parts if p)
    return out or f"{sec} с"


def _stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%d.%m.%Y %H:%M:%S")


def ensure_tables(journal) -> None:
    with journal.lock:
        journal.db.execute("""CREATE TABLE IF NOT EXISTS clock_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, detected_at TEXT, kind TEXT, delta_s INTEGER,
            before_at TEXT, after_at TEXT, user TEXT, shift_id INTEGER)""")
        journal.db.execute("CREATE TABLE IF NOT EXISTS clock_state (k TEXT PRIMARY KEY, v TEXT)")
        journal.db.commit()


def clock_events_for(journal, shift_id: int) -> list[ClockEvent]:
    """События перевода времени, отнесённые к смене (для сменного отчёта)."""
    ensure_tables(journal)
    with journal.lock:
        rows = journal.db.execute("SELECT id, detected_at, kind, delta_s, before_at, after_at, user, shift_id"
                                  " FROM clock_events WHERE shift_id = ? ORDER BY id", (shift_id,)).fetchall()
    return [ClockEvent(*r) for r in rows]


class ClockWatch:
    def __init__(self, journal, wall: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 user: Callable[[], str] = lambda: "", shift_id: Callable[[], int | None] = lambda: None,
                 tolerance: float = TOLERANCE_S, save_every: float = SAVE_EVERY_S):
        self.journal, self.wall, self.mono = journal, wall, mono
        self.user, self.shift_id = user, shift_id
        self.tolerance, self.save_every = tolerance, save_every
        self.on_event: Callable[[ClockEvent], None] = lambda event: None
        self.session_events: list[ClockEvent] = []         # обнаруженные за этот запуск программы
        self._offset: float | None = None
        self._saved_at = 0.0
        self._lock = threading.Lock()
        ensure_tables(journal)

    # ---------- хранение ----------

    def _state(self, key: str) -> str | None:
        with self.journal.lock:
            row = self.journal.db.execute("SELECT v FROM clock_state WHERE k = ?", (key,)).fetchone()
        return row[0] if row else None

    def _set_state(self, key: str, value: str) -> None:
        with self.journal.lock:
            self.journal.db.execute("INSERT OR REPLACE INTO clock_state (k, v) VALUES (?, ?)", (key, value))
            self.journal.db.commit()

    def last_seen(self) -> float | None:
        try:
            return float(self._state("last_seen"))
        except (TypeError, ValueError):
            return None

    def _save_seen(self, now: float) -> None:
        self._set_state("last_seen", repr(now))
        self._saved_at = self.mono()

    def _record(self, kind: str, delta: float, before: float, after: float) -> ClockEvent:
        now = self.wall()
        # имя и смену спрашиваем ДО блокировки базы: они сами читают эту же базу (журнал не вложенный)
        user, shift_id, seconds = self.user() or "", self.shift_id(), int(round(abs(delta)))
        with self.journal.lock:
            cur = self.journal.db.execute(
                "INSERT INTO clock_events (detected_at, kind, delta_s, before_at, after_at, user, shift_id)"
                " VALUES (?,?,?,?,?,?,?)", (_stamp(now), kind, seconds, _stamp(before), _stamp(after), user, shift_id))
            self.journal.db.commit()
            event_id = cur.lastrowid
        event = ClockEvent(event_id, _stamp(now), kind, seconds, _stamp(before), _stamp(after), user, shift_id)
        self.session_events.append(event)
        try:
            self.on_event(event)
        except Exception:  # noqa: BLE001 — подписчик (окно, журнал) не должен ломать слежение
            pass
        return event

    # ---------- слежение ----------

    def start(self) -> list[ClockEvent]:
        """При запуске программы: сравнить часы с последней отметкой в базе; запомнить опорную разность."""
        with self._lock:
            now, mono = self.wall(), self.mono()
            found: list[ClockEvent] = []
            last = self.last_seen()
            if last is not None and now < last - self.tolerance:
                found.append(self._record(BACK, last - now, last, now))
            self._offset = now - mono
            self._save_seen(now)
            return found

    def check(self) -> list[ClockEvent]:
        """Раз в секунду: скачок «часы − секундомер» — время переводили; отметка в базе обновляется раз в полминуты."""
        with self._lock:
            if self._offset is None:
                return []
            now, mono = self.wall(), self.mono()
            found: list[ClockEvent] = []
            offset = now - mono
            drift = offset - self._offset
            if abs(drift) > self.tolerance:
                expected = now - drift
                found.append(self._record(JUMP_BACK if drift < 0 else JUMP_FORWARD, drift, expected, now))
                self._offset = offset
                self._save_seen(now)
            elif mono - self._saved_at >= self.save_every:
                self._save_seen(now)
            return found

    def stop(self) -> None:
        """При выходе: последняя отметка времени."""
        with self._lock:
            if self._offset is not None:
                self._save_seen(self.wall())

    # ---------- смена ----------

    def attach_pending(self, shift_id: int) -> None:
        """События, обнаруженные при закрытой смене, относятся к только что открытой."""
        with self.journal.lock:
            self.journal.db.execute("UPDATE clock_events SET shift_id = ? WHERE shift_id IS NULL", (shift_id,))
            self.journal.db.commit()
