"""Управление АЗС: линии связи, опрос рукавов, продажа (доза -> налив -> итоги), журнал наливов.

Протокол-независимо: один и тот же сценарий работает с «2.0» (АЗТ) и «Искрой».
"""

from __future__ import annotations

import functools
import json
import math
import sqlite3
import sys
import threading
import time
import traceback
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .bases import load_bases, ws_settings
from .emulator import BaseEmulator, PdeLineEmulator, make_emulator
from .fmt import fmt_money
from .protocols.common import (FillResult, LineSettings, NozzleStatus, PresetKind, ProtocolError, Rejected, State,
                               money)
from .protocols.iskra import Iskra
from .protocols.livny import Livny
from .protocols.pde import Pde
from .protocols.topaz20 import Topaz20
from .stationcfg import CLOSE_TIMEOUT_MAX, runtime
from . import exchlog
from .transport import Transport, make_transport

if TYPE_CHECKING:
    from .discounts.calc import Pricing

DRIVERS = {"topaz20": Topaz20, "iskra": Iskra, "pde": Pde, "livny": Livny}
PROTOCOL_NAMES = {"topaz20": "АЗТ 2.0 (Топаз)", "iskra": "Искра", "pde": "PDE (Tatsuno)", "livny": "Ливны (Ливенка)"}
EMERGENCY_CHECK = "аварийный сброс: данные с дисплея ТРК"     # отметка сверки строки аварийного сброса
# налив без заказа, переданный колонкой поста «требует проверки» (после аварийного сброса) — возможно, тот же
# налив, что оператор уже записал с дисплея ТРК: в журнал (налитое не теряется), но с отметкой для сверки
AFTER_EMERGENCY_CHECK = "после аварийного сброса — сверить с записью оператора"
SHIFT_CLOSED_TEXT = "Смена закрыта — откройте смену"
RESET_RETRY_SECONDS = 5.0       # пост «требует проверки»: повтор «Сброса» оставшейся дозы не чаще (общая линия RS-485)
CLOSE_RETRY_SECONDS = 5.0       # автозакрытие не прошло (связь, отказ колонки): повтор не чаще
RESET_STUCK_ATTEMPTS = 3        # после стольких безуспешных «Сбросов» — красное «доза не снимается»


@dataclass
class _ResetTry:
    """Снятие дозы без заказа на посту «требует проверки» — один эпизод на пост. Эпизод кончается, только когда
    доз без заказа на посту нет непрерывно RESET_RETRY_SECONDS (или «Старт»): мигание «разрешено» / «свободна» —
    тот же эпизод, без немедленного повтора, со счётом попыток."""
    at: float                   # когда отправлен последний «Сброс» / останов (часы Station)
    attempts: int = 0
    reported: bool = False      # «отправлен «Сброс»» уже сообщено
    stuck: bool = False         # «доза не снимается» уже сообщено
    calm_since: float | None = None     # с какого момента на посту нет доз без заказа


@dataclass
class Order:
    kind: PresetKind
    value: Decimal                      # литры или рубли
    price: Decimal
    prepaid: Decimal | None = None      # внесено клиентом (для возврата сдачи за недолив)
    payment: str = "наличные"
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    counter_start: Decimal | None = None    # суммарник рукава до налива
    held: bool = False                  # заказ принят, в линию не отправлен (ждёт «Пуск»)
    # «Сброс» («Стоп», «Стоп все», «Отменить заказ») застал налив (Искра: итогов после сброса нет): налито по
    # суммарнику, продажа ждёт «Отменить заказ»
    reset_volume: Decimal | None = None
    accepted: Decimal | None = None     # принято наличными от клиента (для чека и сдачи)
    unverified: bool = False            # после «Сброса» нулевой налив не подтверждён суммарником — проверить продажу
    postpay: bool = False               # постоплата: налив записан как «ждёт оплаты», платит клиент после налива
    pricing: Pricing | None = None      # скидка: price — цена со скидкой (ушла на колонку), base — справочная


@dataclass
class Nozzle:
    line: "Line"
    addr: int                           # сетевой адрес рукава
    pump: int                           # номер ТРК на АЗС
    number: int                         # номер пистолета на ТРК
    fuel: str
    price: Decimal
    status: NozzleStatus = field(default_factory=lambda: NozzleStatus(State.OFFLINE))
    order: Order | None = None
    busy: bool = False                  # идёт команда — не мешать опросом итогов
    awaiting: bool = False              # недолив: ждём решения оператора («Отменить заказ» или «Долив»)
    pending_fill: FillResult | None = None   # АЗТ, режим confirm_first: налив подтверждён «8», итоги ждут решения оператора
    # автозакрытие (close_timeout основания): с какого момента идёт отсчёт, сколько секунд осталось (для окна),
    # раньше какого момента не повторять после сбоя
    close_since: float | None = None
    close_left: int | None = None
    close_retry: float | None = None
    last_fill: FillResult | None = None
    forbidden: bool = False             # запрет в настройках: заказ не принимается, опрос идёт
    tank: int | None = None             # номер резервуара пистолета (None — не определён)

    @property
    def title(self) -> str:
        return f"ТРК {self.pump} · пист. {self.number}"


FILL_KEYS = ("id", "fuel", "preset_kind", "preset_value", "price", "volume", "amount", "prepaid", "refund",
             "payment", "underfilled", "auto_closed", "check", "counter_start", "counter_end", "transaction_no")


def event_text(kind: str, data: object) -> str:
    """Строка события для журнала обмена: что за событие, пистолет, его состояние и заказ; итог налива — главные поля."""
    def nozzle(nz) -> str:
        st = getattr(getattr(nz, "status", None), "state", None)
        order = getattr(nz, "order", None)
        text = f"{nz.title} состояние={getattr(st, 'name', st)}"
        if order is not None:
            text += f" заказ={getattr(order.kind, 'value', order.kind)} {order.value}, цена {order.price}, оплата «{order.payment}»"
        return text
    try:
        if hasattr(data, "title") and hasattr(data, "status"):
            return f"{kind}: {nozzle(data)}"
        if isinstance(data, tuple) and len(data) == 2 and hasattr(data[0], "title") and isinstance(data[1], dict):
            row = {k: data[1][k] for k in FILL_KEYS if data[1].get(k) not in (None, "")}
            return f"{kind}: {nozzle(data[0])} итог={row}"
        if isinstance(data, tuple) and len(data) == 2 and hasattr(data[0], "title"):
            return f"{kind}: {nozzle(data[0])} {data[1]}"
        return f"{kind}: {data!r}"[:300]
    except Exception:  # noqa: BLE001 — журнал не должен ломать продажу
        return f"{kind}"


def paid_of(order: Order | None) -> Decimal | None:
    """Сколько клиент уже оплатил по заказу: внесённое, иначе для «литры» (не постоплата) — литры × цена.
    Одно место для журнала (возврат), кнопки «Чек, возврат» и аварийного сброса."""
    if order is None:
        return None
    if order.prepaid is not None:
        return order.prepaid
    if order.kind == PresetKind.VOLUME and not order.postpay:
        return money(order.value * order.price)
    return None


def _pump_price(nz: Nozzle, pricing: Pricing) -> Decimal:
    """Цена со скидкой, как её примет колонка: вверх до шага цены линии (драйвер округлил бы HALF_UP — тогда
    журнал разошёлся бы с колонкой), но не выше базовой. Шаг не известен — цена расчёта как есть."""
    return pricing.on_step(getattr(nz.line.driver, "price_decimals", None)).price


def _discount_columns(nz: Nozzle, fact: Pricing | None, res: FillResult) -> dict:
    """Колонки скидки строки журнала: без скидки (нет расчёта или скидка 0 ₽) — пусто. Сбой расчёта не теряет
    налив: колонки пустые, сообщение — в stderr."""
    empty = {"base_price": "", "discount": "", "discounts": ""}
    if fact is None:
        return empty
    try:
        total = fact.total(res.volume, res.amount)
        if total <= 0:
            return empty
        return {"base_price": str(fact.base), "discount": str(total),
                "discounts": json.dumps([{"code": a.code, "name": a.name, "sum": str(s)}
                                         for a, s in fact.split(res.volume, res.amount)], ensure_ascii=False)}
    except Exception as e:                                  # noqa: BLE001 — налив важнее колонок скидки
        try:
            print(f"{nz.title}: скидка в журнал не записана: {e!r}", file=sys.stderr)
        except Exception:                                   # нет консоли / кодировка
            pass
        return empty


class Journal:
    """Журнал наливов (SQLite) — основа для отчётов и сверки со счётчиками."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True) if str(path) != ":memory:" else None
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.Lock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS fills (
            id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, finished TEXT, pump INTEGER, nozzle INTEGER,
            addr INTEGER, line TEXT, fuel TEXT, preset_kind TEXT, preset_value TEXT, price TEXT, volume TEXT,
            amount TEXT, prepaid TEXT, refund TEXT, payment TEXT, overfill INTEGER, transaction_no TEXT)""")
        have = {r[1] for r in self.db.execute("PRAGMA table_info(fills)")}
        for col in ("counter_start", "counter_end", "counter_check", "accepted", "paid", "refund_done", "underfilled",
                    "base_price", "discount", "discounts", "auto_closed"):
            if col not in have:                 # журнал от прошлой версии программы
                self.db.execute(f"ALTER TABLE fills ADD COLUMN {col} TEXT")
        # частичный индекс: выборка «ждёт оплаты» идёт на GUI-потоке при каждом кадре/выборе поста
        self.db.execute("CREATE INDEX IF NOT EXISTS fills_unpaid ON fills(id) WHERE paid = '0'")
        self.db.execute("DROP INDEX IF EXISTS fills_refund_open")   # от напоминания «верните на карту», его больше нет
        # посты «требует проверки» после аварийного сброса — переживают перезапуск программы
        self.db.execute("CREATE TABLE IF NOT EXISTS needs_check (pump INTEGER PRIMARY KEY)")
        self.db.commit()

    def needs_check(self) -> set[int]:
        with self.lock:
            return {r[0] for r in self.db.execute("SELECT pump FROM needs_check")}

    def set_needs_check(self, pump: int, on: bool) -> None:
        with self.lock:
            if on:
                self.db.execute("INSERT OR IGNORE INTO needs_check (pump) VALUES (?)", (pump,))
            else:
                self.db.execute("DELETE FROM needs_check WHERE pump = ?", (pump,))
            self.db.commit()

    def add(self, nz: Nozzle, order: Order | None, res: FillResult, counter_end: Decimal | None = None,
            check: str = "", underfilled: bool = False, pricing: Pricing | None = None,
            auto_closed: bool = False) -> dict:
        """check — готовая отметка сверки (напр. «не подтверждено»); без неё сверка по суммарнику.
        pricing — расчёт скидки по факту налива; без него — скидка заказа.

        underfilled — недолив по решению станции (Station.underfilled на момент закрытия): только такие продажи
        дают «Повторить заказ», «Чек, возврат N ₽» и строку возврата.
        auto_closed — продажу закрыла программа по сроку, без оператора: возврат клиенту ещё никто не сделал."""
        fact = pricing if pricing is not None else (order.pricing if order else None)
        paid = paid_of(order)
        refund = (paid - res.amount) if paid is not None else None
        start = order.counter_start if order else None
        if not check and start is not None and counter_end is not None:
            diff = counter_end - start
            check = "ok" if abs(diff - res.volume) <= Decimal("0.02") else f"расхождение: счётчик {diff}, налив {res.volume}"
        row = {
            "started": order.created if order else "", "finished": datetime.now().isoformat(timespec="seconds"),
            "pump": nz.pump, "nozzle": nz.number, "addr": nz.addr, "line": nz.line.name, "fuel": nz.fuel,
            "preset_kind": order.kind.value if order else "", "preset_value": str(order.value) if order else "",
            "price": str(res.price), "volume": str(res.volume), "amount": str(res.amount),
            "prepaid": str(order.prepaid) if order and order.prepaid is not None else "",
            "refund": str(refund) if refund is not None else "", "payment": order.payment if order else "",
            "overfill": int(res.overfill), "transaction_no": res.transaction,
            "counter_start": str(start) if start is not None else "",
            "counter_end": str(counter_end) if counter_end is not None else "", "counter_check": check,
            "accepted": str(order.accepted) if order and order.accepted is not None else "",
            "paid": "0" if order and order.postpay and res.amount > 0 else "",
            "underfilled": "1" if underfilled else "",
            "auto_closed": "1" if auto_closed else "",
            **_discount_columns(nz, fact, res),
        }
        with self.lock:
            cur = self.db.execute(f"INSERT INTO fills ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                                  tuple(row.values()))
            self.db.commit()
        row["id"] = cur.lastrowid
        return row

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            cur = self.db.execute(sql, args)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def unpaid(self, pump: int) -> dict | None:
        """Последняя строка поста, ждущая оплаты (постоплата)."""
        rows = self._rows("SELECT * FROM fills WHERE pump = ? AND paid = '0' ORDER BY id DESC LIMIT 1", (pump,))
        return rows[0] if rows else None

    def settle(self, fill_id: int, payment: str, accepted: Decimal | None) -> dict | None:
        """Оплата постоплаты: ровно один раз (повтор — None). Возвращает строку журнала."""
        with self.lock:
            cur = self.db.execute("UPDATE fills SET paid = '1', payment = ?, accepted = ? WHERE id = ? AND paid = '0'",
                                  (payment, str(accepted) if accepted is not None else "", fill_id))
            self.db.commit()
            if cur.rowcount != 1:
                return None
            cur = self.db.execute("SELECT * FROM fills WHERE id = ?", (fill_id,))
            cols = [c[0] for c in cur.description]
            return dict(zip(cols, cur.fetchone()))

    def mark_refund(self, fill_id: int, who: str) -> bool:
        """Отметить «Возврат сделан»: один раз; повтор — False."""
        stamp = f"{datetime.now().isoformat(timespec='seconds')}|{who}"
        with self.lock:
            cur = self.db.execute("UPDATE fills SET refund_done = ? WHERE id = ? AND (refund_done IS NULL OR refund_done = '')",
                                  (stamp, fill_id))
            self.db.commit()
            return cur.rowcount == 1

    def close(self) -> None:
        """Закрыть файл журнала; повторный вызов безвреден."""
        with self.lock:
            self.db.close()

    def recent(self, limit: int = 200) -> list[dict]:
        with self.lock:
            cur = self.db.execute("SELECT * FROM fills ORDER BY id DESC LIMIT ?", (limit,))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def volume_groups(self, start: datetime, end: datetime) -> list[tuple]:
        """Наливы с finished в [start, end], сгруппированные: (pump, nozzle, fuel, payment, volume, сколько).

        Для расчёта резервуаров: объём складывается в Decimal у вызывающего (без float в SQLite)."""
        with self.lock:
            return self.db.execute(
                "SELECT pump, nozzle, fuel, payment, volume, COUNT(*) FROM fills WHERE finished >= ? AND finished <= ?"
                " GROUP BY pump, nozzle, fuel, payment, volume",
                (start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds"))).fetchall()

    def between(self, start: datetime, end: datetime, payment: str | None = None) -> list[dict]:
        """Наливы с finished в [start, end], по возрастанию времени; payment — только это основание."""
        sql = "SELECT * FROM fills WHERE finished >= ? AND finished <= ?"
        args: list = [start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")]
        if payment is not None:
            sql += " AND payment = ?"
            args.append(payment)
        with self.lock:
            cur = self.db.execute(sql + " ORDER BY finished, id", args)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]


class Line:
    """Линия связи (порт) с несколькими рукавами одного протокола."""

    def __init__(self, name: str, settings: LineSettings, emulator: BaseEmulator | None = None):
        self.name = name
        self.s = settings
        self.emulator = emulator
        self.transport: Transport = make_transport(settings, emulator.handle if emulator else None)
        self.driver = DRIVERS[settings.protocol](self.transport, settings)
        self.nozzles: list[Nozzle] = []
        self.connected = False
        self.error = ""
        self.retired = False                # станция выключается: порт больше не открывается
        self._port_lock = threading.Lock()  # открытие не разойдётся с выключением

    def open(self) -> None:
        with self._port_lock:
            if self.retired:
                self.connected, self.error = False, "линия выключена"
                return
            try:
                self.transport.open()
                self.connected, self.error = True, ""
            except Exception as e:  # noqa: BLE001 — порт занят, нет устройства и т. п.
                self.connected, self.error = False, str(e)

    def retire(self) -> None:
        """Выключение станции: открытие, которое уже идёт, доходит до конца; новых открытий нет."""
        with self._port_lock:
            self.retired = True

    def close(self) -> None:
        try:
            self.transport.close()
        finally:
            self.connected = False


RISKY = (State.AUTHORIZED, State.BMU_PRESET, State.FUELING)    # на колонке доза: без заказа её надо снять


class NotHeld(ProtocolError):
    """«Сброс» снял дозу, но заказ не удержан: налив застал «Сброс» или нулевой налив не подтверждён."""


def _dose_liters(order: Order) -> Decimal:
    """Больше дозы колонка не нальёт: потолок литров по суммарнику (у Искры он с 2 знаками и усечён — разность
    может быть на 0,01 л больше налитого, и сумма вышла бы больше предоплаты). Полный бак — без потолка."""
    if order.kind == PresetKind.VOLUME:
        return order.value
    if order.kind == PresetKind.MONEY and order.price:
        return (order.value / order.price).quantize(Decimal("0.001"), ROUND_DOWN)
    return Decimal("Infinity")


def _per_post(fn):
    """Операция над рукавом — под замком его ТРК («Стоп все» из своего потока не вклинится в середину «Пуск»)."""
    @functools.wraps(fn)
    def wrapper(self, nz, *args, **kwargs):
        with self._lock(nz.pump):
            return fn(self, nz, *args, **kwargs)
    return wrapper


def _nozzle_tank(n: dict, config: dict) -> int | None:
    """Резервуар пистолета: явный "tank", иначе единственный резервуар той же марки, иначе None."""
    if n.get("tank") is not None:
        return int(n["tank"])
    same = [t for t in config.get("tanks") or [] if t.get("fuel") == n["fuel"]]
    return int(same[0]["number"]) if len(same) == 1 and same[0].get("number") is not None else None


class Station:
    """Все линии АЗС + фоновый опрос + операции продажи. События уходят в on_event (для окна программы)."""

    def __init__(self, config: dict, journal: Journal, clock: Callable[[], float] = time.monotonic):
        config = runtime(config)                    # новый формат -> «линия -> пистолеты»; старый — как есть
        self.journal = journal
        self.clock = clock
        self.lines: list[Line] = []
        self.on_event: Callable[[str, object], None] = lambda kind, data: None      # см. свойство on_event
        self.auto_close = bool(config.get("auto_close", True))
        # Закрытие налива оператором — по настройкам вида оплаты:
        # "payments": {"наличные": {"close_confirm": "always"}, ...};  never | underfill | always
        self.payments: dict = config.get("payments", {})
        legacy = config.get("underfill_confirm")
        self.default_close = config.get("close_confirm", "never" if legacy is False else "underfill")
        self.poll_interval = float(config.get("poll_interval", 0.25))
        self.retry_pause = 0.2                      # пауза между повторными опросами после останова (тесты — 0)
        # всё, кроме точного "auto", — «с подтверждением»: опечатка в настройках не открывает налив без «Пуск»
        self.sales_open: Callable[[], bool] = lambda: True      # окно: открыта ли смена; закрыта — отпуска нет
        self.start_mode: str = "auto" if ws_settings(config).get("start_mode") == "auto" else "confirm"
        self._locks: dict[int, threading.RLock] = {}    # по ТРК: команды одного поста не перемешиваются
        self.blocked: set[int] = set()              # ТРК, заблокированные оператором
        self.disabled: set[int] = set()             # ТРК, отключённые от опроса
        self._flags = threading.Lock()              # изменения blocked/disabled и снимки для обхода (разные потоки)
        self.blocked_tanks: set[int] = set()        # заблокированные резервуары: их пистолеты не отпускают
        # посты после аварийного сброса: заблокированы, пока оператор не проверит колонку и не нажмёт «Старт»
        self.needs_check: set[int] = journal.needs_check()
        self.blocked |= self.needs_check
        self._restored: set[int] = set()            # посты needs_check, о восстановлении связи уже сообщено
        self._from_restart: set[int] = set(self.needs_check)    # отметка из базы: первое сообщение — «требует проверки»
        self._resets: dict[int, _ResetTry] = {}     # пост -> текущий эпизод снятия дозы
        self._fueling_seen: set[int] = set()        # id рукавов поста needs_check, уже замеченных в наливе
        self._cash = {b.name for b in load_bases(config) if b.short == "НАЛ"}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # ошибки настроек, из-за которых пистолет не подключён: [(ТРК, текст)] — оператору красным сообщением
        self.config_errors: list[tuple[int, str]] = []
        for lc in config.get("lines", []):
            lc = dict(lc, nozzles=self._unique(lc))
            known = {k: v for k, v in lc.items() if k in LineSettings.__dataclass_fields__ and k != "extra"}
            extra = {k: v for k, v in lc.items() if k not in LineSettings.__dataclass_fields__
                     and k not in ("name", "nozzles")}
            s = LineSettings(**known, extra={**lc.get("extra", {}), **extra})   # direct_start и др. — в extra
            emu = None
            if s.port.lower() == "emulator" and s.protocol == "pde":
                emu = PdeLineEmulator([n["addr"] for n in lc["nozzles"]], clock=clock,
                                      codes=s.extra.get("pde_fuel_codes"), price_decimals=s.currency_decimals,
                                      extended=bool(s.extra.get("pde_extended", False)))
                for side in emu.emu.nozzles.values():
                    side.flow = Decimal(str(lc.get("emulator_flow", "0.8")))
                for n in lc["nozzles"]:
                    emu.nozzles[n["addr"]].fuel = n["fuel"]
            elif s.port.lower() == "emulator":
                emu = make_emulator(s.protocol, [n["addr"] for n in lc["nozzles"]], clock=clock,
                                    currency_decimals=s.currency_decimals,
                                    volume_mode=lc.get("emulator_volume_mode", "remaining"))
                for n in lc["nozzles"]:
                    m = emu.nozzles[n["addr"]]
                    m.fuel, m.price = n["fuel"], Decimal(str(n["price"]))
                    m.flow = Decimal(str(lc.get("emulator_flow", "0.8")))
            line = Line(lc.get("name", s.port), s, emu)
            for n in lc["nozzles"]:
                line.nozzles.append(Nozzle(line, n["addr"], n.get("pump", 1), n.get("number", 1), n["fuel"],
                                           Decimal(str(n["price"])), forbidden=bool(n.get("forbidden", False)),
                                           tank=_nozzle_tank(n, config)))
            self.lines.append(line)

    def set_blocked_tanks(self, tanks: set[int]) -> None:
        """Заменить набор заблокированных резервуаров. Идущий налив не прерывается."""
        with self._flags:
            self.blocked_tanks = set(tanks)

    def _check_tank(self, nz: Nozzle) -> None:
        with self._flags:
            blocked = nz.tank is not None and nz.tank in self.blocked_tanks
        if blocked:
            raise Rejected(f"{nz.title}: резервуар {nz.tank} заблокирован")

    def _unique(self, lc: dict) -> list[dict]:
        """Пистолеты линии без повторов адреса: второй с тем же адресом не подключается (иначе команды одной ТРК
        ушли бы на другую) — ошибка в config_errors."""
        seen: dict[int, dict] = {}
        out = []
        for n in lc.get("nozzles") or []:
            first = seen.get(n["addr"])
            if first is not None:
                self.config_errors.append((n.get("pump", 1), (
                    f"ТРК {n.get('pump', 1)} пист. {n.get('number', 1)}: адрес обмена {n['addr']} на линии "
                    f"«{lc.get('name', '')}» уже у ТРК {first.get('pump', 1)} пист. {first.get('number', 1)} — "
                    f"пистолет не подключён, исправьте адреса в «Параметрах системы»")))
                continue
            seen[n["addr"]] = n
            out.append(n)
        return out

    def _lock(self, pump: int) -> threading.RLock:
        return self._locks.setdefault(pump, threading.RLock())

    @property
    def on_event(self) -> Callable[[str, object], None]:
        return self._emit

    @on_event.setter
    def on_event(self, handler: Callable[[str, object], None]) -> None:
        self._handler = handler

    def _emit(self, kind: str, data: object) -> None:
        """Событие окну; заодно — ключевое событие продажи в подробный журнал обмена (если он включён)."""
        if kind != "io":
            exchlog.log("ПРОДАЖА", event_text(kind, data))
        self._handler(kind, data)

    @property
    def nozzles(self) -> list[Nozzle]:
        return [n for line in self.lines for n in line.nozzles]

    def pumps(self) -> list[int]:
        return sorted({n.pump for n in self.nozzles})

    def find(self, pump: int, number: int) -> Nozzle:
        for n in self.nozzles:
            if n.pump == pump and n.number == number:
                return n
        raise KeyError(f"Нет пистолета {number} на ТРК {pump}")

    # ---------- опрос ----------

    def start(self) -> None:
        for line in self.lines:
            line.open()
            line.transport.log = (lambda d, b, ln=line: (exchlog.log_frame(ln.name, d, b),
                                                         self.on_event("io", (ln.name, d, b))))
        self._thread = threading.Thread(target=self._run, name="poll", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Выключить: опрос останавливается, порты освобождаются и больше не открываются (новая станция по новым
        настройкам займёт их). Событий из старого опроса окну больше нет."""
        self.on_event = lambda kind, data: None
        self._stop.set()
        for line in self.lines:
            line.retire()
        if self._thread:
            self._thread.join(timeout=3)
        for line in self.lines:
            line.close()                    # зависший обмен получает ошибку закрытого порта и кончается
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
            for line in self.lines:
                line.close()

    def take_flags(self, old: Station) -> None:
        """Пересборка по новым настройкам: блокировки («Стоп», «СТОП ВСЕ») и отключения оператора переходят
        на новую станцию для ТРК, которые в ней есть. Вызывать до start()."""
        pumps = set(self.pumps())
        with old._flags:
            blocked, disabled = set(old.blocked), set(old.disabled)
        with self._flags:
            self.blocked |= blocked & pumps
            self.disabled |= disabled & pumps

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as e:  # noqa: BLE001 — опрос не должен молча останавливаться
                traceback.print_exc()
                self.on_event("error", (None, f"Опрос: {e or e.__class__.__name__}"))
            self._stop.wait(self.poll_interval)

    def poll_once(self) -> None:
        for line in self.lines:
            if self._stop.is_set():         # станция выключается — ни линий, ни портов
                return
            if not line.connected:
                line.open()
                if not line.connected:
                    for nz in line.nozzles:
                        if nz.pump in self.disabled:
                            continue
                        self._update(nz, NozzleStatus(State.OFFLINE, error=line.error))
                        self._link_check(nz, nz.status)
                    continue
            for nz in line.nozzles:
                if self._stop.is_set():
                    return
                if nz.busy or nz.pump in self.disabled:
                    continue
                try:
                    st = line.driver.poll(nz.addr)
                except (ProtocolError, Rejected, OSError, ValueError) as e:  # ValueError — кривой адрес PDE
                    st = NozzleStatus(State.OFFLINE, error=str(e))
                prev = nz.status
                self._update(nz, st)
                if nz.pump in self.needs_check:
                    self._link_check(nz, st)
                    st = nz.status
                try:
                    self._auto(nz, prev, st)
                    self._close_waiting(nz)
                except (ProtocolError, Rejected, OSError) as e:     # напр. «Отменить заказ» оператора успел раньше
                    self.on_event("error", (nz, str(e)))

    def _link_check(self, nz: Nozzle, st: NozzleStatus) -> None:
        """Пост «требует проверки»: связь пропала — следующее восстановление снова сообщается оператору."""
        if nz.pump not in self.needs_check:
            return
        if st.state == State.OFFLINE:
            with self._flags:
                self._restored.discard(nz.pump)
        else:
            self._link_back(nz, st)

    def _link_back(self, nz: Nozzle, st: NozzleStatus) -> None:
        """Пост «требует проверки» снова отвечает: доза, оставшаяся на колонке после аварийного сброса, снимается
        сразу (у рукава нет заказа — разрешение или налив без заказа), потом оператору — проверить и «Старт»."""
        entering = st.state == State.FUELING and id(nz) not in self._fueling_seen
        if st.state == State.FUELING:
            self._fueling_seen.add(id(nz))
        else:
            self._fueling_seen.discard(id(nz))
        if st.state in RISKY and nz.order is None:
            self._reset_dose(nz, st, entering)
        else:
            self._calm(nz.pump)
        with self._flags:
            first = nz.pump not in self._restored
            self._restored.add(nz.pump)
            restart = first and nz.pump in self._from_restart
            if first:
                self._from_restart.discard(nz.pump)
        if first:
            text = (f"ТРК {nz.pump} требует проверки — проверьте колонку и нажмите «Старт»" if restart else
                    f"Связь с ТРК {nz.pump} восстановлена — проверьте колонку и нажмите «Старт»")
            self.on_event("link_back", (nz.pump, text))

    def _dose_left(self, pump: int) -> bool:
        """На посту рукав с дозой (разрешение, доза с пульта, налив) без заказа — по последним опросам."""
        return any(n.status.state in RISKY and n.order is None for n in self.nozzles if n.pump == pump)

    def _calm(self, pump: int) -> None:
        """Доз без заказа нет: эпизод снятия кончается, когда так непрерывно RESET_RETRY_SECONDS."""
        rec = self._resets.get(pump)
        if rec is None:
            return
        if self._dose_left(pump):               # соседний рукав ещё с дозой
            rec.calm_since = None
            return
        now = self.clock()
        if rec.calm_since is None:
            rec.calm_since = now
        elif now - rec.calm_since >= RESET_RETRY_SECONDS:
            self._resets.pop(pump, None)

    def _reset_dose(self, nz: Nozzle, st: NozzleStatus, entering: bool = False) -> None:
        """Снять дозу / остановить налив без заказа: не чаще RESET_RETRY_SECONDS на пост (общая линия, доза с
        пульта ТРК); начавшийся налив (entering — рукав только что перешёл в «налив») останавливается сразу, мимо
        этого предела, повторы, пока льёт, — по пределу. «Отправлен «Сброс»» — раз за эпизод; попытка, после которой
        доза снова видна, — безуспешная; после RESET_STUCK_ATTEMPTS безуспешных — «доза не снимается»."""
        now = self.clock()
        rec = self._resets.get(nz.pump)
        if rec is not None:
            rec.calm_since = None               # доза снова видна — тот же эпизод
            if rec.attempts >= RESET_STUCK_ATTEMPTS:
                self._stuck(nz, rec)            # все прошлые попытки безуспешны
            if now - rec.at < RESET_RETRY_SECONDS and not entering:
                return
        else:
            rec = self._resets[nz.pump] = _ResetTry(now)
        rec.at = now
        fuel = st.state == State.FUELING
        drv = nz.line.driver
        rec.attempts += 1
        try:
            with self._lock(nz.pump):
                self._do(nz, lambda: (drv.stop if fuel else drv.cancel)(nz.addr), "останов" if fuel else "сброс дозы")
        except (ProtocolError, Rejected, OSError) as e:
            self.on_event("error", (nz, f"{nz.title}: на колонке доза без заказа — «Сброс» не прошёл ({e}); "
                                        f"проверьте колонку"))
            sent = False
        else:
            sent = True
        self._refresh(nz)
        left = nz.status.state
        if sent and not rec.reported:
            rec.reported = True
            what = "шёл налив" if fuel else "оставалась доза"
            tail = " — закройте налив «Отменить заказ»" if left == State.STOPPED else ""
            self.on_event("reset_sent", (nz, f"{nz.title}: после аварийного сброса на колонке {what} "
                                             f"({st.state.value}) — отправлен «Сброс»{tail}"))
        if left in RISKY and rec.attempts >= RESET_STUCK_ATTEMPTS:
            self._stuck(nz, rec)

    def _stuck(self, nz: Nozzle, rec: _ResetTry) -> None:
        if not rec.stuck:
            rec.stuck = True
            self.on_event("reset_stuck", (nz, f"ТРК {nz.pump}: доза не снимается — проверьте колонку"))

    def _update(self, nz: Nozzle, st: NozzleStatus) -> None:
        changed = (st.state, st.volume, st.nozzle_up, st.error) != (nz.status.state, nz.status.volume,
                                                                      nz.status.nozzle_up, nz.status.error)
        lifted = st.nozzle_up and not nz.status.nozzle_up and nz.status.state != State.OFFLINE
        nz.status = st
        if st.nozzle_up or st.state in (State.OFFLINE, State.ERROR):
            self._stop_countdown(nz)                # кран снят или колонка не отвечает — отсчёт заново
        if changed:
            self.on_event("status", nz)
        if lifted:                                  # кран снят с повешенного (не «связь появилась при снятом кране»)
            self.on_event("nozzle_up", nz)

    def _auto(self, nz: Nozzle, prev: NozzleStatus, st: NozzleStatus) -> None:
        """Автоматическое закрытие налива: доза отпущена, или кран повешен после налива."""
        o = nz.order                                # один раз: «Отменить заказ» из окна может снять его сейчас
        if o is None or o.held:                     # удержанный заказ в линию не уходил — он не при чём
            if st.state == State.FINISHED:          # налив без заказа (напр. после перезапуска программы)
                self.finish(nz)
            return
        natural_end = prev.state in (State.FUELING, State.AUTHORIZED) and st.state in (State.IDLE, State.CALLING) \
            and st.volume > 0                       # Искра: доза отпущена, контроллер сам перешёл в «сброс»
        hung_after_fuel = st.state == State.STOPPED and not st.nozzle_up and self.auto_close
        if not (st.state == State.FINISHED or natural_end or hung_after_fuel):
            return
        mode = "never" if o.postpay else self.close_mode(o)    # постоплата закрывается по факту налива
        under = self.underfilled(nz, st) and not natural_end
        if mode == "always" or (mode == "underfill" and under):
            # вид оплаты с опциями «Печать чека в конце налива» + «Возможность отменить печать чека»:
            # продажу закрывает оператор («Отменить заказ»; при недоливе ещё можно «Долив»)
            if not nz.awaiting:
                if under and getattr(nz.line.driver, "topup_mode", "") == "confirm_first":
                    try:                            # confirm_first: «8» сразу, итоги держим до «Долива» или «Отменить»
                        nz.pending_fill = self._do(nz, lambda: nz.line.driver.confirm(nz.addr), "итоги налива")
                    except (Rejected, ProtocolError):
                        nz.pending_fill = None      # не вышло — ждём оператора по-старому («U» до «8»)
                self._stop_countdown(nz)
                nz.awaiting, nz.close_retry = True, None
                self.on_event("underfill" if under else "await_close", nz)
            return
        self.finish(nz)

    # ---------- автозакрытие без оператора ----------

    def close_timeout(self, order: Order) -> int | None:
        """Сколько секунд ждать оператора, прежде чем закрыть продажу самим; None — ждать бессрочно."""
        p = self.payments.get(order.payment) or {}
        value = p.get("close_timeout")
        if p.get("tech") or order.postpay or not isinstance(value, int) or isinstance(value, bool):
            return None
        return value if 0 <= value <= CLOSE_TIMEOUT_MAX else None

    @staticmethod
    def _stop_countdown(nz: Nozzle) -> None:
        nz.close_since = nz.close_left = None

    def _may_close(self, nz: Nozzle) -> bool:
        """Продажа ждёт оператора, а колонка спокойна: связь есть, кран не снят, топливо не льётся и не разрешено.
        После «Стоп» на посту уже разбирается человек — сами не закрываем. АЗТ 2.0 в «налив окончен» положение
        крана не сообщает — считается повешенным."""
        st = nz.status
        return (nz.awaiting and nz.order is not None and not nz.order.held and not st.nozzle_up
                and st.state not in (State.OFFLINE, State.ERROR, *RISKY)
                and nz.pump not in self.blocked and nz.pump not in self.disabled and nz.pump not in self.needs_check)

    def _close_waiting(self, nz: Nozzle) -> None:
        """Опрос: отсчёт срока основания; вышел — закрыть продажу по факту, как «Отменить заказ» оператора."""
        order = nz.order
        limit = self.close_timeout(order) if order is not None and nz.awaiting else None
        if limit is None or not self._may_close(nz):
            self._stop_countdown(nz)
            return
        now = self.clock()
        if nz.close_since is None:
            nz.close_since = now
        left = limit - (now - nz.close_since)
        nz.close_left = max(0, math.ceil(left))
        if left > 0 or (nz.close_retry is not None and now < nz.close_retry):
            return
        with self._lock(nz.pump):
            # пока ждали замок, оператор мог нажать «Долив» или «Отменить заказ», клиент — снять кран
            if not self._refresh(nz) or nz.order is not order or not self._may_close(nz):
                self._stop_countdown(nz)
                return
            nz.close_retry = now + CLOSE_RETRY_SECONDS
            self.finish(nz, auto=True)
            nz.close_retry = None

    def close_mode(self, order: Order) -> str:
        """Когда закрытие налива ждёт оператора: never | underfill | always — по виду оплаты из config.json."""
        p = self.payments.get(order.payment, {})
        mode = p.get("close_confirm", self.default_close)
        if mode == "never" and p.get("kind") == "cashless" and not p.get("tech"):
            return "underfill"                      # безнал с недоливом ждёт «Чек, возврат N ₽» — возврат на карту
        return mode if mode in ("never", "underfill", "always") else "underfill"

    @staticmethod
    def underfilled(nz: Nozzle, st: NozzleStatus) -> bool:
        """Налито меньше заказа (для «полного бака» недолива не бывает)."""
        o = nz.order
        if o is None or o.kind == PresetKind.FULL or o.postpay:     # постоплата: платят за налитое — недолива нет
            return False
        if o.kind == PresetKind.VOLUME:
            return st.volume < o.value - Decimal("0.01")
        if o.price:
            # колонка отпускает денежную дозу в литрах, округлённых вниз до шага счётчика (100 ₽ / 61,50 = 1,62 л
            # = 99,63 ₽); налита вся такая доза — продажа полная (денежная доза уходит литрами: 1000 / 170 → 5,88)
            step = getattr(nz.line.driver, "volume_step", Decimal("0.01"))
            return st.volume < (o.value / o.price).quantize(step, ROUND_DOWN)
        amount = st.amount if st.amount is not None else money(st.volume * o.price)
        return amount < o.value - Decimal("0.01")

    # ---------- операции ----------

    def _do(self, nz: Nozzle, fn: Callable[[], object], what: str):
        nz.busy = True
        try:
            return fn()
        except Rejected as e:
            raise Rejected(f"{nz.title}: {e}", e.code) from e
        except ProtocolError as e:
            raise ProtocolError(f"{nz.title}: {what} — {e}") from e
        finally:
            nz.busy = False

    @_per_post
    def preset(self, nz: Nozzle, kind: PresetKind, value: Decimal, prepaid: Decimal | None = None,
               payment: str = "наличные", accepted: Decimal | None = None, postpay: bool = False,
               pricing: Pricing | None = None) -> Order:
        """Задать дозу и разрешить налив. Цена — из справочника пистолета, со скидкой — из pricing.
        postpay — постоплата: ничего не внесено (prepaid/accepted нет), налив записывается «ждёт оплаты»."""
        if nz.forbidden:
            raise Rejected(f"{nz.title}: пистолет запрещён в настройках")
        if (self.payments.get(payment) or {}).get("blocked"):
            raise Rejected(f"Основание «{payment}» заблокировано — выберите другое")
        if pricing is not None and pricing.base != nz.price:     # цена сменилась, пока было открыто окно заказа
            raise Rejected(f"{nz.title}: цена изменилась — оформите заказ заново")
        price = _pump_price(nz, pricing) if pricing is not None else nz.price
        self._check_tank(nz)
        if nz.order is not None:
            raise Rejected(f"{nz.title}: уже есть незакрытый заказ")
        other = next((n for n in self.nozzles if n.pump == nz.pump and n is not nz and n.order is not None), None)
        if other is not None:                       # один заказ на пост
            raise Rejected(f"ТРК {nz.pump}: уже есть заказ ({other.title})")
        self._check_sales()
        unpaid = self.journal.unpaid(nz.pump)
        if unpaid is not None:                      # пост ждёт «Расчёт» за прошлую постоплату
            raise Rejected(f"ТРК {nz.pump}: не оплачена постоплата {fmt_money(unpaid['amount'])} ₽ — «Расчёт»")
        self._check_pump(nz)
        if nz.status.state == State.OFFLINE:        # другие рукава ТРК могут отвечать — заказ только на них
            raise Rejected(f"{nz.title}: нет связи с колонкой — заказ не принимается")
        if nz.status.state not in (State.IDLE, State.CALLING):
            raise Rejected(f"{nz.title}: колонка занята ({nz.status.state.value})")
        value = Decimal(value)
        if value <= 0 and kind != PresetKind.FULL:
            raise Rejected("Доза должна быть больше нуля")
        if postpay:                             # ничего не внесено: денежный заказ не получает prepaid = доза
            prepaid, accepted = None, None
        elif kind == PresetKind.MONEY and prepaid is None:
            prepaid = money(value)
        if self.start_mode != "auto":           # в линию ничего не уходит до allow()
            order = Order(kind, value, price, prepaid, payment, held=True, accepted=accepted, postpay=postpay,
                          pricing=pricing)
            nz.order = order
            self.on_event("order", nz)
            return order
        order = Order(kind, value, price, prepaid, payment, counter_start=self._counter(nz),
                      accepted=accepted, postpay=postpay, pricing=pricing)
        self._do(nz, lambda: nz.line.driver.preset(nz.addr, kind, value, order.price), "задание дозы")
        nz.order = order
        self.on_event("order", nz)
        return order

    def _check_sales(self) -> None:
        if not self.sales_open():
            raise Rejected(SHIFT_CLOSED_TEXT)

    def _check_pump(self, nz: Nozzle) -> None:
        if nz.pump in self.blocked:
            raise Rejected(f"ТРК {nz.pump} заблокирована")
        if nz.pump in self.disabled:
            raise Rejected(f"ТРК {nz.pump} отключена")

    @_per_post
    def allow(self, nz: Nozzle) -> None:
        """«Пуск»: отправить удержанный заказ в линию."""
        order = nz.order
        if order is None or not order.held:
            raise Rejected(f"{nz.title}: нет заказа, ожидающего пуска")
        self._check_tank(nz)
        self._check_sales()
        self._check_pump(nz)
        if nz.status.state == State.OFFLINE:
            raise Rejected(f"{nz.title}: нет связи — пуск невозможен")
        if nz.status.state not in (State.IDLE, State.CALLING):
            raise Rejected(f"{nz.title}: колонка занята ({nz.status.state.value})")
        order.counter_start = self._counter(nz)
        self._do(nz, lambda: nz.line.driver.preset(nz.addr, order.kind, order.value, order.price), "задание дозы")
        order.held = False
        self.on_event("order", nz)

    # ---------- перенос удержанного заказа ----------

    def move_check(self, src: Nozzle, dst_pump: int) -> tuple[str, list[Nozzle]]:
        """Можно ли перенести заказ src на ТРК dst_pump: (причина, рукава-кандидаты); причина "" — можно.
        Без замков постов — для показа в окне; move() повторяет проверку под замками."""
        if not self.sales_open():
            return SHIFT_CLOSED_TEXT, []
        post = [n for n in self.nozzles if n.pump == dst_pump]
        if any(n.order is not None for n in post):
            return "есть заказ", []
        with self._flags:
            blocked, disabled = dst_pump in self.blocked, dst_pump in self.disabled
            tanks = set(self.blocked_tanks)
        if blocked:
            return "заблокирована", []
        if disabled:
            return "отключена", []
        if self.journal.unpaid(dst_pump) is not None:
            return "ждёт оплаты", []
        same = sorted((n for n in post if n.fuel == src.fuel), key=lambda n: n.number)
        if not same:
            return f"нет {src.fuel}", []
        why = [(n, self._move_target(src.order, n, tanks)) for n in same]
        cands = [n for n, r in why if not r]
        return ("", cands) if cands else (why[0][1], [])

    @staticmethod
    def _move_target(order: Order | None, dst: Nozzle, tanks: set[int]) -> str:
        """Причина, по которой рукав dst не примет заказ переносом ("" — примет)."""
        if dst.status.state == State.OFFLINE:
            return "нет связи"
        if dst.status.state not in (State.IDLE, State.CALLING):
            return "занята"
        if order is not None and order.kind == PresetKind.VOLUME and order.price != dst.price:
            return "цена другая"                # литры при другой цене — другая сумма, оплаченная уже по старой
        if dst.forbidden:
            return "запрещён"
        if dst.tank is not None and dst.tank in tanks:
            return f"резервуар {dst.tank} заблокирован"
        return ""

    def move(self, src: Nozzle, dst_pump: int, dst_number: int | None = None) -> Nozzle:
        """Перенести удержанный заказ (ждёт «Пуск») с рукава src на ТРК dst_pump. Колонкам ничего не отправляется:
        доза уйдёт драйвером новой ТРК по «Пуску». Замки обеих ТРК — по возрастанию номера (встречные переносы не
        сцепляются); все проверки — под замками («Стоп все», «Пуск», новый заказ не вклинятся)."""
        if dst_pump == src.pump:
            raise Rejected(f"Перенос на ТРК {dst_pump}: заказ уже на этой ТРК")
        low, high = sorted((src.pump, dst_pump))
        with self._lock(low), self._lock(high):
            order = src.order
            if order is None or not order.held:
                raise Rejected(f"{src.title}: заказ уже отправлен на колонку — «Отменить заказ»")
            reason, cands = self.move_check(src, dst_pump)
            if reason:
                raise Rejected(f"Перенос на ТРК {dst_pump}: {reason}")
            if dst_number is None:
                if len(cands) > 1:
                    raise Rejected(f"Перенос на ТРК {dst_pump}: выберите рукав")
                dst = cands[0]
            else:
                dst = next((n for n in self.nozzles if n.pump == dst_pump and n.number == dst_number
                            and n.fuel == src.fuel), None)
                if dst is None:
                    raise Rejected(f"Перенос на ТРК {dst_pump}: нет пист. {dst_number} {src.fuel}")
                with self._flags:
                    tanks = set(self.blocked_tanks)
                reason = self._move_target(order, dst, tanks)
                if reason:
                    raise Rejected(f"Перенос на ТРК {dst_pump}: {reason}")
            if order.kind != PresetKind.VOLUME:     # денежный / «полный бак» — по цене нового рукава
                order.price = dst.price
            dst.order, src.order = order, None
            self.on_event("order", src)
            self.on_event("order", dst)
            self.on_event("moved", (src, dst))
            return dst

    # ---------- блокировка и отключение ТРК ----------

    def _post_flag(self, group: set[int], pump: int, on: bool) -> None:
        with self._flags:
            changed = (pump in group) != on
            if changed:
                group.add(pump) if on else group.discard(pump)
        if changed:
            self.on_event("post", pump)

    def block(self, pump: int) -> None:
        self._post_flag(self.blocked, pump, True)

    def unblock(self, pump: int) -> None:
        """«Старт». Пост «требует проверки» (аварийный сброс) — только при связи с колонкой: без неё доза могла
        остаться на ТРК, а снятая отметка уже не даст послать «Сброс», когда связь вернётся."""
        with self._lock(pump):
            if pump in self.needs_check:
                off = next((n for n in self.nozzles if n.pump == pump and self.link_lost(n)), None)
                if off is not None:
                    raise Rejected(f"ТРК {pump}: нет связи — пост требует проверки; «Старт» после восстановления "
                                   f"связи и проверки колонки")
                pending = next((n for n in self.nozzles if n.pump == pump and n.order is None
                                and n.status.state in (State.STOPPED, State.FINISHED)), None)
                if pending is not None:             # налив после сброса ещё не в журнале
                    raise Rejected(f"ТРК {pump}: сначала закройте налив кнопкой «Отменить заказ»")
                if self._dose_left(pump):
                    raise Rejected(f"ТРК {pump}: доза ещё на колонке — дождитесь сброса или проверьте колонку")
                self._set_needs_check(pump, False)
            self._post_flag(self.blocked, pump, False)

    def _set_needs_check(self, pump: int, on: bool) -> None:
        self.journal.set_needs_check(pump, on)          # сначала база: отметка не теряется при перезапуске
        with self._flags:
            self.needs_check.add(pump) if on else self.needs_check.discard(pump)
            self._restored.discard(pump)
            self._from_restart.discard(pump)
            self._resets.pop(pump, None)
            self._fueling_seen -= {id(n) for n in self.nozzles if n.pump == pump}
        self.on_event("post", pump)

    def disable(self, pump: int) -> None:
        """Отключить от опроса можно только свободный пост: все рукава в ожидании или без связи и без заказов."""
        with self._lock(pump):
            if pump not in self.disabled:
                busy = [n for n in self.nozzles if n.pump == pump
                        and (n.order is not None or n.status.state not in (State.IDLE, State.OFFLINE))]
                if busy:
                    n = busy[0]
                    why = "есть заказ" if n.order is not None else n.status.state.value
                    raise Rejected(f"ТРК {pump}: отключить нельзя — {n.title}: {why}")
            self._post_flag(self.disabled, pump, True)

    def enable(self, pump: int) -> None:
        self._post_flag(self.disabled, pump, False)

    def stop_all(self) -> None:
        """«СТОП ВСЕ»: заблокировать все ТРК, остановить наливы и снять разрешения.

        Сначала — рукава, которые по последнему опросу льют или разрешены (без лишнего опроса), потом остальные
        (с опросом; рукава без связи не опрашиваются). Разрешённый, но не начатый заказ остаётся удержанным
        (можно дать «Пуск» после start_all или отменить) — только если подтверждено, что ничего не налито.
        Ошибки остановов не прячутся: после обхода всех постов — ProtocolError со списком ТРК."""
        for pump in self.pumps():
            self.block(pump)
        self._stop_report("«Стоп все»", *self._stop_nozzles([nz for nz in self.nozzles]))

    def stop_post(self, pump: int) -> None:
        """«Стоп» поста: то же, что «Стоп все», но для одного поста — блокировка, останов налива, удержание заказа.

        Повтор на заблокированном посту, где ничего не льёт и не разрешено, — только блок («Старт» = unblock)."""
        was_blocked = pump in self.blocked
        self.block(pump)
        pumping = any(nz.pump == pump and nz.status.state in (State.FUELING, State.AUTHORIZED)
                      for nz in self.nozzles)
        if was_blocked and not pumping:                 # прошлый останов не удался — на льющем посту повторяем
            return
        self._stop_report(f"«Стоп» ТРК {pump}", *self._stop_nozzles([nz for nz in self.nozzles if nz.pump == pump]))

    @staticmethod
    def _stop_report(what: str, failed: list[str], unheld: list[str]) -> None:
        """Ошибка «Стоп» / «Стоп все» после обхода постов. «Сброс», заставший налив, — не неудача останова:
        колонка остановлена, но заказ не удержан (налитое ждёт «Отменить заказ»)."""
        parts = (["не удалось остановить — " + "; ".join(failed)] if failed else []) + unheld
        if parts:
            raise ProtocolError(f"{what}: " + "; ".join(parts))

    def _stop_nozzles(self, nozzles: list[Nozzle]) -> tuple[list[str], list[str]]:
        """Общая часть «Стоп» и «Стоп все»: сначала рукава, что по последнему опросу льют или разрешены (кэш),
        потом остальные (с опросом, без связи не опрашиваются). Возвращает (неудачи останова, неудержанные заказы)."""
        failed: list[str] = []
        unheld: list[str] = []
        live = [nz for nz in nozzles if nz.pump not in self.disabled]
        first = [nz for nz in live if nz.status.state in (State.FUELING, State.AUTHORIZED)]
        rest = [nz for nz in live if all(nz is not f for f in first) and nz.status.state != State.OFFLINE]
        for nz, cached in [(nz, True) for nz in first] + [(nz, False) for nz in rest]:
            try:
                with self._lock(nz.pump):
                    if not cached:
                        self._refresh(nz)
                    try:
                        self._stop_nozzle(nz)
                    except Rejected:
                        if not cached:
                            raise
                        self._refresh(nz)               # кэш устарел: налив мог уже закончиться
                        self._stop_nozzle(nz)
            except NotHeld as e:                        # остановлено, но налив застал «Сброс»
                unheld.append(str(e))
            except (ProtocolError, Rejected, OSError) as e:
                failed.append(f"ТРК {nz.pump} · пист. {nz.number} ({e})")
        return failed, unheld

    def _stop_nozzle(self, nz: Nozzle) -> None:
        st = nz.status
        if st.state == State.AUTHORIZED and nz.order is not None and not nz.order.held and st.volume == 0:
            self._hold(nz)
        elif st.state in (State.FUELING, State.AUTHORIZED):
            self.stop_fuel(nz)

    def _hold(self, nz: Nozzle) -> None:
        """Снять дозу с колонки и сохранить заказ как неотправленный — только если подтверждено, что не налито.

        Налив мог начаться между опросом и «Сбросом» (у 2.0 «Сброс» тогда — останов): такая продажа
        закрывается обычным порядком, с заказом, а повторно полную дозу «Пуском» дать нельзя."""
        order = nz.order
        start = order.counter_start
        self._do(nz, lambda: nz.line.driver.cancel(nz.addr), "снятие дозы")
        fresh = self._refresh(nz)
        st = nz.status
        if fresh and st.state in (State.FINISHED, State.STOPPED) and st.volume > 0:
            return                                  # закроется через finish() с заказом (опрос / «Отменить заказ»)
        moved = None
        if start is not None:
            end = self._counter(nz)
            moved = end - start if end is not None else None
        if (moved is not None and moved > Decimal("0.01")) or (fresh and st.volume > 0):
            # Искра: «Сброс» во время налива — колонка в «сбросе», итогов нет; продажу закрывает «Отменить заказ»
            # с литрами по суммарнику и с заказом
            order.reset_volume = moved if moved is not None and moved > Decimal("0.01") else st.volume
            self.on_event("order", nz)
            raise NotHeld(f"{nz.title}: «Сброс» застал налив — отпущено {order.reset_volume} л, "
                          f"заказ не удержан, закройте продажу («Отменить заказ»)")
        # ноль доказан суммарником; без суммарника — только статусом 2.0 (у Искры 0 после «Сброса» ничего не значит)
        if moved is None and (not fresh or nz.line.s.protocol == "iskra"):
            order.unverified = True
            self.on_event("order", nz)
            raise NotHeld(f"{nz.title}: налив мог начаться во время «Сброса» (нулевой налив не подтверждён)"
                          f" — заказ не удержан, проверьте продажу")
        order.held, order.counter_start = True, None
        if st.state == State.FINISHED:              # 2.0: после «Сброса» — «налив окончен» с нулём
            self.finish(nz)
        nz.order = order
        self.on_event("order", nz)

    def start_all(self) -> None:
        with self._flags:                           # «Стоп» поста из своего потока может блокировать сейчас
            pumps = sorted(p for p in self.blocked if p not in self.needs_check)   # «требует проверки» — «Старт» поста
        for pump in pumps:
            self.unblock(pump)

    @_per_post
    def stop_fuel(self, nz: Nozzle) -> None:
        self._do(nz, lambda: nz.line.driver.stop(nz.addr), "останов")

    @_per_post
    def resume(self, nz: Nozzle) -> None:
        self._check_tank(nz)
        self._check_sales()
        self._check_pump(nz)                       # «Стоп все» / блокировка — долива нет
        self._do(nz, lambda: nz.line.driver.resume(nz.addr), "долив")
        nz.awaiting, nz.pending_fill = False, None
        self.on_event("order", nz)

    @_per_post
    def authorize_bmu(self, nz: Nozzle) -> None:
        if nz.forbidden:
            raise Rejected(f"{nz.title}: пистолет запрещён в настройках")
        self._check_tank(nz)
        self._check_sales()
        if nz.order is not None and nz.order.held:
            raise Rejected(f"{nz.title}: есть заказ, ожидающий пуска — сначала «Пуск» или «Отменить заказ»")
        self._do(nz, lambda: nz.line.driver.authorize(nz.addr), "разрешение дозы с пульта")

    @_per_post
    def cancel(self, nz: Nozzle, stop: bool = False, confirm_unverified: bool = False) -> None:
        """«Отменить заказ»: освободить пост от заказа; налитое всегда закрывается в журнал по факту.

        Удержанный — снять без команд; налитое (остановлен, недолив, «Сброс» застал налив) — finish; отправленная
        доза — «Сброс» с проверкой суммарником. Идущий налив — только с stop=True (оператор подтвердил «Остановить
        налив и отменить заказ?»): останов, как «Стоп» поста, но без блокировки поста, потом finish. Нет заказа и
        ожидания — ничего, кроме остановленного налива без заказа (перезапуск программы во время налива): он идёт в
        журнал. Отправленный заказ на свободной колонке (колонка сама сняла дозу) — по суммарнику: не сдвинулся —
        снять, сдвинулся — налитое в журнал, неизвестен — заказ остаётся «не подтверждён»; снять такой можно только
        с confirm_unverified (оператор подтвердил) — со строкой журнала 0 л «не подтверждено».
        Если заказ всё же остался (нет связи и т. п.) — ошибка с причиной, заказ виден на посту."""
        if nz.order is None and not nz.awaiting and nz.status.state != State.STOPPED:
            return                                      # опрос уже закрыл продажу: колонке команд не шлём
        if nz.order is not None and nz.order.held:      # в линию не отправлялся
            nz.order = None
            self.on_event("order", nz)
            return
        if nz.status.state == State.FUELING:
            if not stop:
                raise Rejected(f"{nz.title}: начался налив — нажмите «Отменить заказ» ещё раз")
            self._stop_for_cancel(nz)
        if nz.status.state in (State.STOPPED, State.FINISHED) or nz.awaiting or \
                (nz.order is not None and nz.order.reset_volume is not None):     # налитое при «Сбросе» — в журнал
            self.finish(nz)
        elif nz.status.state == State.AUTHORIZED and nz.order is not None:
            # отправленный заказ: «Сброс» — только с проверкой суммарником (налив мог начаться после опроса;
            # у Искры он закончится нулём)
            try:
                self._hold(nz)
            except NotHeld:
                if nz.order is None or nz.order.reset_volume is None:
                    raise                                   # ноль не подтверждён — заказ остаётся, проверить
                self.finish(nz)                             # «Сброс» застал налив: продажа по суммарнику сразу
            else:
                if nz.order is not None and nz.order.held:      # ноль подтверждён — заказ снимается
                    nz.order = None
                    self.on_event("order", nz)
                elif nz.order is not None:                      # 2.0: «Сброс» стал остановом — продажа по факту
                    self.finish(nz)
        elif nz.order is not None:
            self._drop_sent(nz, confirm_unverified)
        if nz.order is not None:
            raise ProtocolError(f"{nz.title}: заказ не снят (колонка: {nz.status.state.value}) — "
                                f"повторите «Отменить заказ»")

    def _drop_sent(self, nz: Nozzle, confirm_unverified: bool) -> None:
        """Отправленный заказ, колонка не в наливе/разрешении/итогах (2.0 сама сняла дозу: таймаут, перезагрузка,
        после «нет связи»; Искра после «Сброса»). «Сброс» на всякий случай (CAN — дозы уже нет), потом суммарник."""
        order = nz.order
        try:
            self._do(nz, lambda: nz.line.driver.cancel(nz.addr), "отмена дозы")
        except (ProtocolError, Rejected, OSError):
            pass                                        # дозы уже нет (CAN) или нет связи — решает суммарник
        fresh = self._refresh(nz)
        state = nz.status.state
        if fresh and state == State.FINISHED:           # 2.0: после «Сброса» — «налив окончен»; налитое — в журнал
            self.finish(nz)
            return
        if fresh and state in (State.FUELING, State.AUTHORIZED, State.STOPPED):
            raise Rejected(f"{nz.title}: колонка в состоянии «{state.value}» — нажмите «Отменить заказ» ещё раз")
        # дальше — только свежий ответ «свободна»: без связи доза может оставаться на ТРК (суммарник и «Да»
        # оператора здесь ничего не доказывают)
        if fresh and state == State.ERROR:
            raise Rejected(f"{nz.title}: колонка неисправна — доза может оставаться на ТРК; "
                           f"заказ снимется после восстановления колонки")
        if fresh and state not in (State.IDLE, State.CALLING, State.OFFLINE):     # напр. доза с пульта ТРК
            raise Rejected(f"{nz.title}: колонка в состоянии «{state.value}» — доза может оставаться на ТРК; "
                           f"заказ снимется, когда колонка освободится")
        if not fresh or state not in (State.IDLE, State.CALLING):
            raise Rejected(f"{nz.title}: нет связи с колонкой — доза может оставаться на ТРК; "
                           f"заказ снимется после восстановления связи")
        moved = None
        if order.counter_start is not None:
            end = self._counter(nz)
            moved = end - order.counter_start if end is not None else None
            if moved is not None and moved < 0:         # суммарник «назад» — сбой, ноль не доказан
                moved = None
        if moved is not None and moved > Decimal("0.01"):
            order.reset_volume = moved                  # налито без итогов колонки — по суммарнику
            self.finish(nz)
            return
        if moved is not None:                           # ноль доказан суммарником
            nz.order, nz.awaiting = None, False
            self.on_event("order", nz)
            return
        if confirm_unverified:                          # оператор проверил колонку и снимает заказ
            res = FillResult(Decimal(0), Decimal(0), order.price)
            under = self.underfilled(nz, res)
            nz.order, nz.awaiting = None, False
            row = self.journal.add(nz, order, res, check="не подтверждено", underfilled=under)
            self.on_event("fill", (nz, row))
            return
        if not order.unverified:
            order.unverified = True
            self.on_event("order", nz)
        raise NotHeld(f"{nz.title}: налив не подтверждён суммарником — заказ не снят; проверьте колонку и "
                      f"нажмите «Отменить заказ» ещё раз")

    def link_lost(self, nz: Nozzle) -> bool:
        """Нет связи с рукавом: последний опрос не удался (опрос ставит «нет связи») или линия закрыта."""
        return nz.status.state == State.OFFLINE or not nz.line.connected

    def emergency_prepaid(self, order: Order) -> Decimal | None:
        """Сколько клиент внёс наличными за заказ (что возвращать при аварийном сбросе); безнал и постоплата — None."""
        if order.postpay or order.payment not in self._cash:
            return None
        return paid_of(order)

    @_per_post
    def emergency_close(self, nz: Nozzle, volume: Decimal, amount: Decimal) -> dict:
        """«Аварийный сброс заказа»: отправленный заказ на посту без связи. Налитое — со слов оператора (дисплей
        ТРК) — строка журнала с отметкой EMERGENCY_CHECK (и 0 л — для учёта события); заказ снимается; пост
        блокируется и помечается «требует проверки» (в базе): когда связь вернётся, доза на колонке снимется опросом.
        Связь есть (или вернулась к записи), заказа нет, удержанный, налитое известно по суммарнику — Rejected."""
        order = nz.order
        if order is None or order.held:
            raise Rejected(f"{nz.title}: нет отправленного заказа")
        if order.reset_volume is not None:
            raise Rejected(f"{nz.title}: налитое известно по суммарнику — нажмите «Отменить заказ»")
        if not self.link_lost(nz) or (nz.line.connected and self._refresh(nz) and nz.status.state != State.OFFLINE):
            raise Rejected(f"{nz.title}: связь с колонкой есть — нажмите «Отменить заказ»")
        volume = Decimal(volume).quantize(Decimal("0.01"), ROUND_HALF_UP)
        amount = Decimal(amount).quantize(Decimal("0.01"), ROUND_HALF_UP)
        if volume < 0 or amount < 0:
            raise Rejected("Налитое не может быть меньше нуля")
        self.block(nz.pump)                             # сначала блок: новый заказ на пост не встанет
        self._set_needs_check(nz.pump, True)
        prepaid = self.emergency_prepaid(order)
        jorder = order if order.prepaid is not None or prepaid is None else replace(order, prepaid=prepaid)
        res = FillResult(volume, amount, order.price or nz.price)
        row = self.journal.add(nz, jorder, res, check=EMERGENCY_CHECK,     # сбой записи — заказ остаётся
                               underfilled=self.underfilled(nz, res))
        nz.order, nz.awaiting, nz.last_fill = None, False, res
        row["cash_return"] = max(Decimal(0), prepaid - amount) if prepaid is not None else None
        self.on_event("fill", (nz, row))
        self.on_event("order", nz)
        return row

    def _stop_for_cancel(self, nz: Nozzle) -> None:
        """Останов налива для «Отменить заказ» — тем же путём, что «Стоп» поста, но без блокировки поста.
        После останова налитое закрывает finish(); не остановилось — ошибка, заказ остаётся."""
        failed, _unheld = self._stop_nozzles([nz])      # «Сброс» вместо останова — налитое в reset_volume
        if failed:
            raise ProtocolError(f"{nz.title}: налив не остановлен — " + "; ".join(failed))
        for i in range(3):                              # колонка может ещё пару опросов отвечать «налив»
            if i:
                time.sleep(self.retry_pause)
            self._refresh(nz)
            if nz.status.state != State.FUELING:
                return
        raise ProtocolError(f"{nz.title}: налив не остановлен — колонка продолжает налив")

    def _counter(self, nz: Nozzle) -> Decimal | None:
        """Литровый суммарник рукава; None, если колонка не отдаёт достоверное значение."""
        try:
            t = self._do(nz, lambda: nz.line.driver.totals(nz.addr), "суммарник")
            return t.volume if t.valid else None
        except (ProtocolError, Rejected, OSError):
            return None

    def _refresh(self, nz: Nozzle) -> bool:
        """Опросить рукав сейчас; False — статус получить не удалось (остался прежний)."""
        try:
            self._update(nz, nz.line.driver.poll(nz.addr))
            return True
        except (ProtocolError, Rejected, OSError):
            return False

    @_per_post
    def finish(self, nz: Nozzle, auto: bool = False) -> dict | None:
        """Снять итоги налива, записать в журнал, освободить колонку. Пустой налив (0 л) в журнал не пишется.
        auto — закрывает программа по сроку: и 0 л пишется строкой, иначе внесённые клиентом деньги пропали бы без следа.

        Под замком поста состояние проверяется заново: «Отменить заказ» и автозакрытие опросом могли сойтись, и
        проигравший не должен запрашивать итоги у уже свободной колонки (АЗТ 2.0 ответит CAN)."""
        o = nz.order
        if nz.pending_fill is not None:                     # АЗТ, режим confirm_first: «8» уже отправлена, итоги сохранены
            res, nz.pending_fill = nz.pending_fill, None
        elif o is not None and o.reset_volume is not None:    # Искра после «Сброса»: итоги — по суммарнику
            vol = min(o.reset_volume, _dose_liters(o))
            res = FillResult(vol, money(vol * o.price), o.price)
        elif nz.status.state not in (State.FINISHED, State.STOPPED) and (o is None or o.held):
            nz.awaiting = False                             # ожидание без продажи — устаревшее
            return None                                     # закрывать нечего: продажу уже закрыли
        else:
            res = self._do(nz, lambda: nz.line.driver.finish(nz.addr), "итоги налива")
        if res.price == 0:
            res.price = nz.order.price if nz.order else nz.price
        if res.amount == 0 and res.volume:
            res.amount = money(res.volume * res.price)
        under = self.underfilled(nz, res)               # то же решение, что при закрытии налива в _auto
        fact = None
        if nz.order is not None and not nz.order.held and nz.order.pricing is not None:
            fact = nz.order.pricing
            try:                                            # порог по факту налива: цена не выше заказанной
                res.price, res.amount, fact = fact.by_fact(res.volume, res.amount, res.price)
            except Exception as e:                          # налив не теряется — по данным колонки
                try:
                    print(f"{nz.title}: пересчёт скидки по факту не удался: {e!r}", file=sys.stderr)
                except Exception:                           # нет консоли / кодировка — налив важнее сообщения
                    pass
        held = nz.order if nz.order is not None and nz.order.held else None    # неотправленный заказ остаётся
        order, nz.order, nz.last_fill, nz.awaiting = None if held else nz.order, held, res, False
        self._stop_countdown(nz)
        row = None
        if res.volume > 0 or (auto and order is not None):
            after = order is None and nz.pump in self.needs_check   # возможно, уже записан оператором
            row = self.journal.add(nz, order, res, counter_end=self._counter(nz),
                                   check=AFTER_EMERGENCY_CHECK if after else "", underfilled=under, pricing=fact,
                                   auto_closed=auto)
            self.on_event("fill", (nz, row))
            if after:
                self.on_event("after_emergency", (nz, row))
        else:
            self.on_event("order", nz)
        self._refresh(nz)
        return row

    @_per_post
    def set_price(self, nz: Nozzle, price: Decimal) -> None:
        price = Decimal(price)
        if nz.status.state not in (State.IDLE, State.CALLING, State.OFFLINE):
            raise Rejected(f"{nz.title}: цену можно менять, только когда колонка свободна")
        if nz.status.state != State.OFFLINE:
            self._do(nz, lambda: nz.line.driver.set_price(nz.addr, price), "установка цены")
        nz.price = price
        if nz.line.emulator:
            nz.line.emulator.nozzles[nz.addr].price = price

    def totals(self, nz: Nozzle):
        return self._do(nz, lambda: nz.line.driver.totals(nz.addr), "суммарники")


def load_config(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def default_config() -> dict:
    """Демонстрационная АЗС на имитаторе: 2 ТРК по протоколу 2.0 и 1 ТРК по Искре."""
    return {
        "station": "АЗС (демо)",
        "auto_close": True,
        "poll_interval": 0.25,
        "payments": {
            "наличные": {"short": "НАЛ", "default": True},
            "банковская карта": {"short": "Б/Н", "close_confirm": "never"},
            "технологический отпуск": {"short": "ТЕХ", "tech": True, "close_confirm": "never"},
        },
        "workstation": {},
        "tanks": [
            {"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": 6500},
            {"number": 2, "fuel": "АИ-95", "capacity": 10000, "volume": 4000},
            {"number": 3, "fuel": "ДТ", "capacity": 20000, "volume": 9000},
        ],
        "lines": [
            {"name": "Линия 1 — АЗТ 2.0", "protocol": "topaz20", "port": "emulator", "baudrate": 4800,
             "bytesize": 7, "parity": "E", "stopbits": 2, "currency_decimals": 2, "emulator_flow": "1.5",
             "nozzles": [
                 {"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "61.50"},
                 {"addr": 2, "pump": 1, "number": 2, "fuel": "АИ-95", "price": "69.50"},
                 {"addr": 3, "pump": 2, "number": 1, "fuel": "АИ-92", "price": "61.50"},
                 {"addr": 4, "pump": 2, "number": 2, "fuel": "ДТ", "price": "74.90"},
             ]},
            {"name": "Линия 2 — Искра", "protocol": "iskra", "port": "emulator", "baudrate": 9600,
             "bytesize": 8, "parity": "N", "stopbits": 1, "emulator_flow": "1.5",
             "nozzles": [
                 {"addr": 1, "pump": 3, "number": 1, "fuel": "АИ-95", "price": "69.50"},
                 {"addr": 2, "pump": 3, "number": 2, "fuel": "ДТ", "price": "74.90"},
             ]},
        ],
    }


__all__ = ["Station", "Journal", "Nozzle", "Order", "Line", "load_config", "default_config", "PROTOCOL_NAMES"]
