"""Строка сообщений оператора: доска и правила станции. Без Qt — окно только показывает результат."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from .controller import Station
from .protocols.common import State
from .ui.postmodel import fmt_liters, fmt_money, offline_text, underfill_refund

GREEN_SECONDS = 10      # зелёное (хорошее) сообщение живёт столько секунд с момента post, дальше — в истории
ROTATE_SECONDS = 5      # смена показываемого сообщения
HISTORY_SIZE = 100

TEXT_Z = "Смена подходит к 24 часам — снимите Z-отчёт, иначе касса заблокируется"
TEXT_TANKER = "Не закончен приём бензовоза (резервуар {tank}, начат в {time}) — завершите приём"


class Level(str, Enum):
    RED = "red"             # срочно: деньги, топливо, продажа не идёт
    YELLOW = "yellow"       # внимание: сделать, но не прямо сейчас
    GREY = "grey"           # состояние: не тревога (мёртвый остаток, нет права)
    GREEN = "green"         # хорошо: связь восстановлена, смена открыта — гаснет само


_ORDER = {Level.RED: 0, Level.YELLOW: 1, Level.GREY: 2, Level.GREEN: 3}


@dataclass
class Message:
    key: str
    level: Level
    text: str
    pump: int | None = None
    since: float = 0.0
    ttl: float | None = None        # секунд жизни; None — держится, пока причину не снимут


class MessageBoard:
    def __init__(self) -> None:
        self._items: dict[str, Message] = {}
        self._history: list[Message] = []

    def post(self, key: str, level: Level, text: str, pump: int | None = None, *, now: float,
             ttl: float | None = None) -> None:
        """`ttl` — сообщение гаснет само через столько секунд (зелёное — всегда, по умолчанию GREEN_SECONDS)."""
        if level == Level.GREEN and ttl is None:
            ttl = GREEN_SECONDS
        old = self._items.get(key)
        if old is not None and old.level == level and _alive(old, now):
            old.text, old.pump = text, pump          # since сохраняется
            return
        msg = Message(key, level, text, pump, now, ttl)
        self._items[key] = msg
        self._history.append(msg)
        del self._history[:-HISTORY_SIZE]

    def has(self, key: str) -> bool:
        return key in self._items

    def get(self, key: str) -> Message | None:
        return self._items.get(key)

    def keys(self) -> list[str]:
        return list(self._items)

    def clear(self, key: str) -> None:
        self._items.pop(key, None)

    def active(self, now: float) -> list[Message]:
        live = [m for m in self._items.values() if _alive(m, now)]
        # красные, жёлтые, серые, зелёные; внутри уровня — по времени появления (sorted устойчива)
        return sorted(live, key=lambda m: (_ORDER[m.level], m.since))

    def history(self) -> list[Message]:
        return list(self._history)

    def current(self, now: float) -> tuple[Message | None, int, int]:
        """Показываемое в строке сообщение (по кругу) и его номер из скольких."""
        act = self.active(now)
        if not act:
            return None, 0, 0
        i = int(now // ROTATE_SECONDS) % len(act)
        return act[i], i + 1, len(act)


def _alive(m: Message, now: float) -> bool:
    return m.ttl is None or now - m.since < m.ttl


LINK_BACK_AFTER = 3     # «Связь с ТРК восстановлена» — только если связи не было хотя бы столько секунд


def _set(board: MessageBoard, on: bool, key: str, text: str, pump: int, now: float, level: Level = Level.RED) -> None:
    if on:
        board.post(key, level, text, pump, now=now)
    else:
        board.clear(key)


def check_station(board: MessageBoard, station: Station, now_dt: datetime, now: float, stale_minutes: int) -> None:
    """Ставит и снимает сообщения о связи, недоливе и незавершённом заказе. Отключённые ТРК молчат.
    Ошибки настроек станции (пистолет не подключён) — жёлтые, пока станция не пересобрана."""
    current = set()
    for i, (pump, text) in enumerate(station.config_errors):
        key = f"config:{pump}:{i}"
        current.add(key)
        board.post(key, Level.YELLOW, text, pump, now=now)
    for key in board.keys():
        if key.startswith("config:") and key not in current:
            board.clear(key)
    for pump in station.pumps():
        nzs = [n for n in station.nozzles if n.pump == pump]
        if pump in station.disabled:
            for k in ("link", "underfill", "stale", "reset"):
                board.clear(f"{k}:{pump}")
            continue
        off = offline_text(nzs)            # «Нет связи с ТРК» (красное) — только когда молчат все пистолеты
        whole = all(n.status.state == State.OFFLINE for n in nzs)
        lost = board.get(f"link:{pump}")
        if (not off and lost is not None and now - lost.since >= LINK_BACK_AFTER
                and not board.has(f"link_back:{pump}")):     # «…восстановлена — нажмите «Старт»» — уже красное
            board.post(f"link_ok:{pump}", Level.GREEN, f"Связь с ТРК {pump} восстановлена", pump, now=now)
        _set(board, bool(off), f"link:{pump}", f"Нет связи с ТРК {pump}" if whole else f"ТРК {pump}, {off}", pump,
             now, Level.RED if whole else Level.YELLOW)
        under = next((n for n in nzs if n.awaiting and n.order is not None
                      and Station.underfilled(n, n.status)), None)
        _set(board, under is not None, f"underfill:{pump}",
             f"ТРК {pump}: недолив — оформите возврат "
             f"{fmt_money(underfill_refund(under)) if under else ''} ₽", pump, now)
        # «Сброс» застал налив: не снимается успешными операциями — только закрытием продажи
        reset = next((n for n in nzs if n.order is not None
                      and (n.order.reset_volume is not None or n.order.unverified)), None)
        if reset is None:
            text = ""
        elif reset.order.reset_volume is not None:
            text = (f"{reset.title}: при «Сбросе» налито {fmt_liters(reset.order.reset_volume)} л — "
                    f"закройте продажу («Отменить заказ»)")
        else:
            text = (f"{reset.title}: нулевой налив не подтверждён — проверьте колонку и "
                    f"нажмите «Отменить заказ»")
        _set(board, reset is not None, f"reset:{pump}", text, pump, now)
        stale = False
        for n in nzs:
            if n.order is not None and n.order.created and n.status.state != State.FUELING:
                try:
                    age = (now_dt - datetime.fromisoformat(n.order.created)).total_seconds()
                except ValueError:
                    continue
                stale = stale or age > stale_minutes * 60
        _set(board, stale, f"stale:{pump}",
             f"ТРК {pump}: заказ не завершён больше {stale_minutes} минут — завершите или отмените", pump, now,
             Level.YELLOW)
