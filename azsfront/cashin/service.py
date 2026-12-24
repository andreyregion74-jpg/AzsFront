"""Служба приёма наличных: свой поток, порт, сеанс приёма, решение по каждой купюре. Без Qt.

Деньги — только после ответа приёмника «купюра в кассете». До команды «в кассету» купюра уже записана в базу, поэтому
после обрыва связи, питания или перезапуска программы её судьба выясняется (`_recover`), а что выяснить нельзя —
спорная купюра: сама не зачисляется и не пропадает.

Поток только вызывает `step()`; тесты вызывают его сами, с подставными часами. События (`on_event(kind, data)`) идут
из потока службы — окно переносит их в свой поток сигналом:
  status (AcceptorStatus) · accepting (None) · credited ((номинал, внесено)) · returned ((номинал, причина)) ·
  rejected (причина) · disputed (номинал) · finished ((сеанс, итог)) · offline (AcceptorError) · fault (текст)."""

from __future__ import annotations

import sqlite3
import threading
import time
import traceback
from decimal import Decimal
from typing import Callable

from .. import exchlog
from ..controller import Journal
from ..protocols.common import LineSettings
from ..transport import make_transport
from . import ccnet as cc
from .base import DEFAULTS, DRIVER_NAMES, CashAcceptor
from .journal import INTERRUPTED, CashInJournal
from .model import AcceptorError, AcceptorEvent, AcceptorStatus, BillType

POLL_S, ANSWER_S = 0.2, 0.3
FAILS, RETRY_S = 5, 3.0             # столько неудач подряд — «нет связи»; переподключение
FATE_S, READY_S = 15.0, 30.0        # ожидание судьбы купюры; ожидание готовности после сброса
STACK_TRIES = 3

CLOSED, RECOVER, WAIT_RETURN, INIT, READY = "closed", "recover", "wait_return", "init", "ready"
POWER = (cc.POWER_UP, cc.POWER_UP_VALIDATOR, cc.POWER_UP_STACKER)
RESTING = (cc.IDLE, cc.DISABLED)
EVENTS = (cc.STACKED, cc.RETURNED, cc.REJECTING)


class CashInService:
    def __init__(self, acceptor: CashAcceptor, journal: CashInJournal, cfg: dict | None = None,
                 clock: Callable[[], float] = time.monotonic, emulator=None):
        cfg = {**DEFAULTS, **(cfg or {})}
        self.acceptor, self.journal, self.clock, self.emulator = acceptor, journal, clock, emulator
        self.allowed = {Decimal(str(x)) for x in cfg["denominations"]}
        self.max_amount = Decimal(str(cfg["max_amount"]))
        self.currencies = {str(c).upper() for c in cfg["currency_codes"]}
        self.capacity, self.warn = int(cfg["cassette_capacity"]), int(cfg["cassette_warn"])
        self.on_event: Callable[[str, object], None] = lambda kind, data: None
        self.accepted = Decimal(0)
        self.last_error: AcceptorError | None = None
        self.types: dict[int, BillType] = {}    # таблица приёмника
        self._types_on: list[int] = []          # из неё — разрешённые нам
        self._known: tuple = ()                 # номиналы нашей валюты
        self.model = self.serial = ""
        self._lock = threading.RLock()          # сеанс: поток окна и поток службы
        self._phase = CLOSED
        self._deadline = 0.0                    # конец текущего ожидания (фазы)
        self._retry_at = self._reset_at = 0.0
        self._fails = 0
        self._fault = ""
        self._code: int | None = None
        self._last: AcceptorEvent | None = None
        self._enabled: bool | None = None       # что велено приёмнику; None — неизвестно
        self._sid: int | None = None
        self._limit = Decimal(0)
        self._done: Callable | None = None
        self._finishing = False
        self._finish_by = 0.0
        self._bill: tuple[int, BillType] | None = None      # (строка журнала, купюра), судьба выясняется
        self._bill_by = 0.0
        self._confirmed = False                 # `81` получен, но база ещё не записала
        self._tries = 0
        self._returning: tuple[BillType | None, str] | None = None
        self._blocked = ""                      # приём остановлен до переподключения (работа без удержания)
        self._status: AcceptorStatus | None = None
        self._cassette = 0
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._running = False

    # ---------- управление ----------

    def start(self) -> None:
        if self._thread is not None:
            return
        self.begin()
        self._running = True
        self._thread = threading.Thread(target=self._run, name="cashin", daemon=True)
        self._thread.start()

    def begin(self) -> None:
        """Подобрать из базы то, что осталось от прошлого запуска."""
        self.journal.interrupt_open()
        row = self.journal.pending()
        if row is not None:
            self._bill = (row["id"], BillType(row["bill_type"], row["amount"], row["currency"]))
            self.journal.dispute_older(row["id"])
        self._bill_by = self.clock() + READY_S + FATE_S
        self._cassette = self.journal.cassette_count()

    def stop(self) -> bool:
        """Дождаться судьбы купюры, выключить приём, освободить порт. False — поток не остановился."""
        th, self._thread = self._thread, None
        if th is None:
            return True
        self._running = False
        self._wake.set()
        th.join(FATE_S + 5)
        return not th.is_alive()

    def _run(self) -> None:
        try:
            while self._running:
                self._safe_step()
                self._wake.wait(POLL_S)
                self._wake.clear()
            end = self.clock() + FATE_S
            with self._lock:
                self._finishing = True
            while (self._bill or self._returning) and self._phase != CLOSED and self.clock() < end:
                self._safe_step()
                time.sleep(POLL_S)
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        try:
            if self._phase == READY:
                self.acceptor.disable()
        except AcceptorError:
            pass
        finally:
            self.acceptor.close()
            self._phase = CLOSED
            if self._sid is not None:
                try:
                    self.journal.close_session(self._sid, INTERRUPTED)
                except sqlite3.Error:
                    traceback.print_exc()

    def _safe_step(self) -> None:
        try:
            self.step()
        except Exception:  # noqa: BLE001 — сбой шага не останавливает приём денег
            traceback.print_exc()

    # ---------- сеанс ----------

    @property
    def busy(self) -> bool:
        """Идёт приём денег: настройки не применять, программу не закрывать."""
        return self._sid is not None or self._bill is not None and self._phase == READY

    @property
    def ready(self) -> bool:
        return (self._phase == READY and not self._fault and not self._blocked and bool(self._types_on)
                and self._cassette < self.capacity)

    def start_session(self, limit: Decimal | None = None, purpose: str = "sale") -> int:
        """Включить приём. Приёмник не готов или сеанс уже идёт — AcceptorError."""
        with self._lock:
            if self._sid is not None:
                raise AcceptorError("busy", "приём наличных уже идёт")
            if not self.ready:
                raise AcceptorError("not_ready", self.status().text or "купюроприёмник не готов")
            self._limit = min(self.max_amount, Decimal(str(limit))) if limit is not None else self.max_amount
            self.accepted, self._done, self._finishing = Decimal(0), None, False
            self._sid = self.journal.open_session(self._limit, purpose)
            self._wake.set()
            return self._sid

    def finish_session(self, done: Callable[[Decimal | None, AcceptorError | None], None] | None = None) -> None:
        """Закончить приём; `done(итог, ошибка)` — когда выяснится судьба последней купюры."""
        with self._lock:
            if self._sid is None:
                if done:
                    done(None, AcceptorError("no_session", "приём наличных не идёт"))
                return
            self._done, self._finishing = done, True
            self._finish_by = self.clock() + FATE_S
            self._wake.set()

    def _finish(self) -> None:
        with self._lock:
            sid, total, done, err = self._sid, self.accepted, self._done, None
            try:
                self.journal.close_session(sid)
            except sqlite3.Error as e:
                err = AcceptorError("db", f"сеанс не записан: {e}")
            self._sid, self._done, self._finishing = None, None, False
        if done:
            try:
                done(total, err)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        self._emit("finished", (sid, total))

    # ---------- спорные купюры и кассета (окно проверки) ----------

    def resolve(self, bill_id: int, credit: bool, who: str) -> bool:
        ok = self.journal.resolve(bill_id, credit, who)
        with self._lock:
            self._cassette = self.journal.cassette_count()
            if self._sid is not None:
                self.accepted = self.journal.session(self._sid)["total"]
        return ok

    def reset_cassette(self, who: str) -> None:
        self.journal.reset_cassette(who)
        self._cassette = self.journal.cassette_count()

    # ---------- состояние ----------

    def status(self) -> AcceptorStatus:
        if self._phase == CLOSED:
            text = f"не отвечает: {self.last_error}" if self.last_error else "ещё не опрошен"
        elif self._fault or self._blocked:
            text = self._fault or self._blocked
        elif self._phase != READY:
            text = "готовится"
        elif self._cassette >= self.capacity:
            text = "кассета полна по счёту — выньте купюры и обнулите счётчик"
        elif not self._types_on:
            text = "в приёмнике нет ни одного разрешённого номинала"
        else:
            text = "идёт приём" if self._sid is not None else "готов"
        return AcceptorStatus(self._phase != CLOSED, self.ready, text, self.model, self.serial,
                              self._known, self._cassette)

    def missing(self) -> list[Decimal]:
        """Разрешённые номиналы, которых нет в таблице приёмника (вероятно, старая прошивка)."""
        return sorted(self.allowed - set(self._known)) if self.types else []

    def _ours(self, b: BillType) -> bool:
        return b.currency.upper() in self.currencies

    def _emit(self, kind: str, data=None) -> None:
        exchlog.log("КУПЮРЫ", f"{kind}: {data}")
        try:
            self.on_event(kind, data)
        except Exception:  # noqa: BLE001 — сбой подписчика не останавливает приём
            traceback.print_exc()

    def _emit_status(self) -> None:
        st = self.status()
        if st != self._status:
            self._status = st
            self._emit("status", st)

    # ---------- шаг ----------

    def step(self) -> None:
        """Один круг: сроки, один опрос приёмника, решение."""
        with self._lock:
            if self._confirmed:
                self._credit()                          # база не записалась в прошлый раз
            now = self.clock()
            if self._bill and not self._confirmed and now >= self._bill_by:
                self._dispute("приёмник не сообщил, где купюра")
            try:
                self._exchange(now)
                self._fails = 0
            except AcceptorError as e:
                self._failed(e, now)
            self._check_finish(now)
        self._emit_status()

    def _failed(self, e: AcceptorError, now: float) -> None:
        self._fails += 1
        exchlog.log("КУПЮРЫ", f"ошибка обмена {e.code}: {e.text}")
        if self._phase == CLOSED or self._fails >= FAILS:
            first = self.last_error is None             # об обрыве — один раз, а не каждые 3 с
            self.acceptor.close()
            self._phase, self._enabled, self._last = CLOSED, None, None
            self._fails, self._retry_at, self.last_error = 0, now + RETRY_S, e
            if first:
                self._emit("offline", e)

    def _check_finish(self, now: float) -> None:
        if not self._finishing or self._sid is None:
            return
        quiet = (self._phase != READY or self._fault or self._enabled is False and self._code in RESTING)
        if self._bill is None and (quiet and self._returning is None or now >= self._finish_by):
            self._finish()
        elif self._confirmed and now >= self._finish_by:
            self._finish()                              # база не пишет: сеанс закрыть, купюру записать позже

    def _exchange(self, now: float) -> None:
        if self._phase == CLOSED:
            if now < self._retry_at:
                return
            self.acceptor.open()
            self._phase, self._blocked, self._fault = RECOVER, "", ""
            self._reset_at = 0.0
        if self._phase == READY:
            self._switch()
        ev = self.acceptor.poll()
        repeat = ev == self._last and ev.code in EVENTS
        self._last, self._code = ev, ev.code
        fault = cc.FAULTS.get(ev.code, "")
        if fault and ev.code == cc.FAILURE and ev.data is not None:
            fault += f" {ev.data:02X}"
        if fault:
            if fault != self._fault:
                self._fault = fault
                self._emit("fault", fault)
            if self._phase != READY:
                self._deadline = now + READY_S
            return
        if self._fault:                                 # устранено: выяснить купюру и сбросить приёмник
            self._fault = ""
            if self._phase == READY:
                self._phase = RECOVER
        {RECOVER: self._recover, WAIT_RETURN: self._wait_return, INIT: self._init,
         READY: self._work}[self._phase](ev, now, repeat)

    def _reset(self, phase: str, now: float) -> None:
        self.acceptor.reset()
        self._phase, self._enabled, self._returning, self._last = phase, None, None, None
        self._reset_at, self._deadline = now, now + READY_S

    # --- после подключения: до сброса приёмник ещё может помнить судьбу купюры ---

    def _same(self, ev: AcceptorEvent) -> bool:
        return self._bill is not None and ev.data == self._bill[1].index

    def _recover(self, ev: AcceptorEvent, now: float, _repeat: bool) -> None:
        if self._bill is None or self._confirmed:
            if ev.code == cc.STACKED and not self._confirmed:
                self._stray(ev)
            self._reset(INIT, now)
        elif ev.code == cc.STACKED and self._same(ev):
            self._credit()
            self._reset(INIT, now)
        elif ev.code == cc.RETURNED and self._same(ev):
            self._returned()
            self._reset(INIT, now)
        elif ev.code in (cc.STACKING, cc.RETURNING, cc.BUSY):
            self._bill_by = min(self._bill_by, now + FATE_S)
        elif ev.code == cc.ESCROW and self._same(ev):
            self.acceptor.return_bill()
            self._bill_by = min(self._bill_by, now + FATE_S)
        elif ev.code == cc.POWER_UP_VALIDATOR:
            self._reset(WAIT_RETURN, now)
            self._bill_by = now + FATE_S
        else:
            self._dispute(f"после обрыва приёмник ответил {ev.code:02X}")
            self._reset(INIT, now)

    def _wait_return(self, ev: AcceptorEvent, now: float, _repeat: bool) -> None:
        """Питание пропало с купюрой в приёмнике: после сброса он должен её вернуть."""
        if self._bill is None:
            self._phase = INIT
        elif ev.code == cc.RETURNED and self._same(ev):
            self._returned()
            self._phase = INIT
        elif ev.code == cc.STACKED and self._same(ev):
            self._credit()
            self._phase = INIT
        elif ev.code in RESTING:
            self._dispute("приёмник не подтвердил возврат после включения")
            self._phase = INIT

    def _stray(self, ev: AcceptorEvent) -> None:
        """`81` без нашей купюры: повтор уже записанной или укладка без команды программы."""
        last = self.journal.last_bill()
        if last is not None and last["bill_type"] == ev.data:
            return
        self._unexpected(ev)

    def _unexpected(self, ev: AcceptorEvent) -> None:
        bill = self.types.get(ev.data)
        self.journal.add_disputed(self._sid, bill, "уложена без команды программы", self.serial)
        self._cassette = self.journal.cassette_count()
        self._blocked = "приёмник укладывает купюры без разрешения программы — приём остановлен"
        self._emit("disputed", bill.amount if bill else Decimal(0))

    def _init(self, ev: AcceptorEvent, now: float, _repeat: bool) -> None:
        if ev.code in RESTING:
            self.model, self.serial = self.acceptor.identify()
            self.types = self.acceptor.bill_table()
            ours = {i: b.amount for i, b in self.types.items() if self._ours(b)}
            self._known = tuple(sorted(set(ours.values())))
            self._types_on = [i for i, amount in ours.items() if amount in self.allowed]
            self.acceptor.disable()
            self._enabled, self._phase, self.last_error = False, READY, None
        elif ev.code in POWER and now - self._reset_at >= RETRY_S or now >= self._deadline:
            self._reset(INIT, now)

    # --- работа ---

    def _switch(self) -> None:
        want = (self._sid is not None and not self._finishing and self.ready)
        if want != self._enabled:
            if want:
                self.acceptor.enable(self._types_on)
            else:
                self.acceptor.disable()
            self._enabled = want

    def _work(self, ev: AcceptorEvent, now: float, repeat: bool) -> None:
        code = ev.code
        if code in POWER or code == cc.INITIALIZE:      # приёмник перезапустился сам
            self._phase, self._enabled = RECOVER, None
            self._recover(ev, now, repeat)
        elif code == cc.ESCROW:
            self._escrow(ev, now)
        elif code == cc.STACKED:
            if self._same(ev) and not self._confirmed:
                self._credit()
            elif not repeat:
                if self._bill:
                    self._dispute("приёмник назвал другую купюру")
                self._unexpected(ev)
        elif code == cc.RETURNED:
            if self._bill and not self._confirmed:
                self._returned()
            elif not repeat:
                bill, reason = self._returning or (self.types.get(ev.data), "приёмник вернул сам")
                self._returning = None
                self.journal.add_returned(self._sid, bill, reason, self.serial)
                self._emit("returned", (bill.amount if bill else Decimal(0), reason))
        elif code == cc.REJECTING:
            if not repeat:
                self._emit("rejected", cc.REJECTS.get(ev.data, "не принята"))
        elif code == cc.ACCEPTING:
            self._emit("accepting")
        elif code in RESTING:
            self._returning = None
            if (code == cc.IDLE) != bool(self._enabled):
                self._enabled = None                    # приёмник забыл команду — повторить

    def _escrow(self, ev: AcceptorEvent, now: float) -> None:
        if self._bill and not self._confirmed:          # ответ на STACK потерялся или команда не принята
            if self._tries >= STACK_TRIES:
                self.acceptor.return_bill()
            else:
                self._tries += 1
                self.acceptor.stack()
            return
        if self._returning:
            self.acceptor.return_bill()
            return
        bill = self.types.get(ev.data)
        reason = self._refusal(bill)
        if not reason:
            try:
                bid = self.journal.stacking(self._sid, bill, self.serial)
            except sqlite3.Error as e:
                reason = f"база не записалась: {e}"
            else:
                self._bill, self._bill_by, self._tries = (bid, bill), now + FATE_S, 1
                self.acceptor.stack()
                return
        self._returning = (bill, reason)
        self.acceptor.return_bill()

    def _refusal(self, bill: BillType | None) -> str:
        """Почему купюру вернуть; пусто — принять."""
        if self._confirmed:
            return "предыдущая купюра ещё не записана"
        if self._sid is None or self._finishing:
            return "приём закончен"
        if bill is None:
            return "неизвестная купюра"
        if not self._ours(bill):
            return f"чужая валюта {bill.currency}"
        if bill.amount not in self.allowed:
            return "этот номинал не принимается"
        if self.accepted + bill.amount > self._limit:
            return f"больше предела {self._limit} ₽"
        if self._cassette >= self.capacity:
            return "кассета полна"
        return ""

    # --- судьба купюры ---

    def _credit(self) -> None:
        bid, bill = self._bill
        self._confirmed = True                          # деньги в кассете: дальше только записать
        try:
            done = self.journal.credit(bid)
        except sqlite3.Error:
            traceback.print_exc()                       # повтор — следующим шагом
            return
        self._bill, self._confirmed = None, False
        self._cassette = self.journal.cassette_count()
        if done:
            if self._sid is not None:
                self.accepted = self.journal.session(self._sid)["total"]
            self._emit("credited", (bill.amount, self.accepted))

    def _returned(self) -> None:
        bid, bill = self._bill
        self.journal.returned(bid, "приёмник вернул")
        self._bill = None
        self._emit("returned", (bill.amount, "приёмник вернул"))

    def _dispute(self, reason: str) -> None:
        bid, bill = self._bill
        self.journal.dispute(bid, reason)
        self._bill = None
        self._cassette = self.journal.cassette_count()
        self._emit("disputed", bill.amount)


def make_cashin(config: dict, journal: Journal) -> CashInService | None:
    """Служба по разделу `cash_acceptor` конфига; приёмника нет — None. Неизвестный драйвер — ValueError."""
    cfg = config.get("cash_acceptor") or {}
    name = cfg.get("driver") or ""
    if not name:
        return None
    if name not in DRIVER_NAMES:
        raise ValueError(f"Неизвестный драйвер купюроприёмника «{name}»")
    cfg = {**DEFAULTS, **cfg}
    emulator = None
    if str(cfg["port"]).lower() == "emulator":
        from .emul import CcnetEmulator
        emulator = CcnetEmulator()
    line = LineSettings(protocol="ccnet", port=str(cfg["port"]), baudrate=int(cfg["baudrate"]), bytesize=8, parity="N",
                        stopbits=1, timeout=ANSWER_S)
    transport = make_transport(line, emulator.handle if emulator else None)
    acceptor = cc.CcnetAcceptor(transport, int(cfg["address"]), ANSWER_S)
    return CashInService(acceptor, CashInJournal(journal), cfg, emulator=emulator)
