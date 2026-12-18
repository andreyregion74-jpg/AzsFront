"""Ядро тестера PDE. Без Qt.

Всё делается короткими шагами `Tester.tick()`: шаг поиска — один адрес, шаг опроса — все найденные ТРК. Ничего не
ждёт внутри шага, поэтому «Стоп» срабатывает и во время поиска, и во время подбора кода.

Поиск ничего не меняет на колонках: опрос ENQ, запрос статуса S и данных отпуска D. Управляющие команды (C0/C1, доза A,
закрытие транзакции) уходят только по действию пользователя.

Подбор кода: колонка включается, только если последняя цифра дозы совпадает с кодом топлива снятого рукава
(параметр P24). Поэтому код ищется при снятом кране: доза отправляется с кодами по очереди, пока колонка
не перейдёт в состояние «доза принята»."""

from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from ..protocols.common import LineSettings, ProtocolError, Rejected, digits, money
from ..protocols.pde import ACK, CAN, ENQ, Pde, encode, encode_ctrl
from ..transport import LoopTransport, Transport

ADDR_MIN, ADDR_MAX = 1, 50          # адрес раздаточного места — параметр P21 колонки
LIFT_WAIT_S = 60.0                  # сколько ждать снятия крана после «Пуск»
ACCEPT_WAIT_S = 3.0                 # сколько ждать перехода в «доза принята» после каждого кода
ANSWER_WAIT_S = 1.0                 # сколько ждать ответа на запрос (S, D, X): колонка может готовить его не сразу
FRAME_GAP_S = 0.03                  # пауза между кадрами на живой линии: сразу после ответа колонка может не слушать
ACK_DELAYS_S = (0.01, 0.02, 0.04, 0.08, 0.0)    # задержка подтверждения: колонка не сразу отпускает линию RS-485
ACK_REPEATS = 2                     # столько повторов одного сообщения подряд — значит, ACK до колонки не дошёл
OFFLINE_POLL_S = 2.0                # молчащую ТРК опрашивать реже, чтобы не тормозить линию
LIVE_POLL_S = 0.4                   # столько во время налива ждать данных от колонки, потом запросить их (D)
STATUS_TEXT = {"": "на связи, статуса нет", "0": "заблокирована", "1": "ожидание", "2": "кран снят",
               "3": "доза принята", "4": "отпуск окончен"}


class LineDriver(Pde):
    """Драйвер одной ТРК: пропускает эхо своих кадров и сам узнаёт формат (стандартный / расширенный)."""

    def __init__(self, transport: Transport, settings: LineSettings):
        super().__init__(transport, settings)
        self.auto_format = True
        self.format_known = False
        self.direct = ""                    # данные, присланные вместо ACK
        self.last_text, self.repeats = "", 0        # повторы одного сообщения: подтверждение не доходит
        self.ack_tried = 0                  # сколько задержек ACK уже испробовано без успеха
        self.on_ack_lost = lambda text: None
        self.fills = 0                      # сколько сообщений d получено
        self.last_fill = ""                 # сумма и объём из последнего d
        self.old_fill = ""                  # они же на момент отправки дозы — цифры прошлого отпуска

    def _read_frame(self, timeout):
        sent = getattr(self.t, "last_sent", b"")
        deadline = time.monotonic() + timeout
        while True:
            raw, f, err = super()._read_frame(max(deadline - time.monotonic(), 0.0))
            if not sent or raw != sent:
                return raw, f, err
            sent = b""                      # эхо (двухпроводная линия) — читаем дальше, уже ответ колонки

    def _absorb(self, side, text):
        if text[:1] == "d" and self.auto_format and len(text) in (21, 27):
            self.extended, self.format_known = len(text) == 27, True
        if text[:1] == "d":
            fill = text[5:21 if self.extended else 17]
            if self._side(side).wait_zero:      # после дозы колонка может повторить цифры прошлого отпуска,
                self.old_fill = self.old_fill or fill
                if fill != self.old_fill:       # а нулевых не прислать вовсе: другие цифры — уже наш налив
                    self._side(side).wait_zero = False
            self.fills, self.last_fill = self.fills + 1, fill
        super()._absorb(side, text)

    def _enq(self, side):
        """Колонка повторяет сообщение, пока не получит ACK, и остальные (статус) держит в очереди за ним.
        Увидев повторы — сменить задержку подтверждения."""
        text = super()._enq(side)
        if text is None or text != self.last_text:
            self.last_text, self.repeats = text or "", 0
            self.ack_tried = 0
            return text
        self.repeats += 1
        if self.repeats >= ACK_REPEATS and self.ack_tried < len(ACK_DELAYS_S):
            self.repeats = 0
            self.ack_tried += 1
            if self.ack_tried == len(ACK_DELAYS_S):
                self.on_ack_lost(text)
            self.t.next_ack_delay()
        return text

    def _send(self, side, text, what):
        """Как в основном драйвере, но ответ сразу данными (без ACK) — тоже «принято»."""
        self.direct, last = "", ""
        self.repeats = 0                    # после команды то же сообщение — ещё не повтор
        for _ in range(max(1, self.s.retries)):
            self.t.flush_input()
            self.t.write(encode(side, text))
            try:
                _, f, err = self._read_frame(self.s.timeout)
            except ProtocolError as e:
                last = str(e)
                continue
            if f is not None and f.trk == side:
                if f.ctrl == ACK:
                    return
                if f.ctrl is None and not err:
                    self.t.write(encode_ctrl(side, ACK))
                    self._absorb(side, f.text)
                    self.direct = f.text
                    return
            last = f"ответ {f}" if f else "ответ неразборчив"
        raise ProtocolError(f"«{what}» ({text}): {last}")

    def _ask(self, side, text, answer, what):
        """Если колонка не отвечает на S, но сама уже сообщила состояние, хватит его — иначе не закрыть налив."""
        try:
            return self._request(side, text, answer, what)
        except ProtocolError:
            sd = self._side(side)
            if text == "S" and sd.online and sd.status:
                return f"s11{sd.status}{sd.hose_up}"
            raise

    def _request(self, side, text, answer, what):
        """Запрос с ожиданием по времени: «сказать нечего» (CAN) сразу после запроса — ещё не отказ."""
        self._send(side, text, what)
        if self.direct.startswith(answer):
            return self.direct
        got, deadline = [], time.monotonic() + ANSWER_WAIT_S
        while True:
            msg = self._enq(side)
            if msg is not None:
                if msg.startswith(answer):
                    return msg
                got.append(msg)
            elif time.monotonic() >= deadline:
                break
            if time.monotonic() >= deadline + 1:            # колонка говорит без остановки, но не о том
                break
            if msg is None:
                time.sleep(0.01)
        raise ProtocolError(f"на «{what}» ({text}) колонка ответила ACK, но данных не прислала"
                            + (f"; прислала: {', '.join(got[-4:])}" if got else ""))

    def dose_text(self, liters: Decimal, price: Decimal, code: int) -> str:
        try:
            vol = digits(liters, 8 if self.extended else 6, 2)
        except ValueError:
            raise Rejected(f"доза {liters} л не помещается в формат колонки", "DOSE_FORMAT") from None
        p = self._price_digits(price)
        return f"A0{vol}0{p}{code}" if self.extended else f"A0{vol}{p}{code}"


class TapTransport(Transport):
    """Обёртка канала: помнит последний кадр (для отсева эха), держит паузу между кадрами, пишет обмен в журнал."""

    def __init__(self, inner: Transport):
        super().__init__()
        self.inner = inner
        self.last_sent = b""
        self.gap = 0.0 if isinstance(inner, LoopTransport) else FRAME_GAP_S
        self.ack_delay = 0.0 if isinstance(inner, LoopTransport) else ACK_DELAYS_S[0]
        self.t_last = 0.0                   # когда на линии последний раз что-то было
        self.received = bytearray()         # всё, что пришло после последней отправки

    def open(self):
        self.inner.log = lambda d, b: self.log(d, b) if self.log else None
        self.inner.open()

    def close(self):
        self.inner.close()

    def write(self, data):
        ack = len(data) == 4 and data[3] == ACK
        pause = self.t_last + (self.ack_delay if ack else self.gap) - time.monotonic()
        if pause > 0:
            time.sleep(pause)
            self.inner.flush_input()        # запоздавшее эхо и хвосты прошлого обмена
        self.last_sent = data
        self.received.clear()
        self.inner.write(data)
        self.t_last = time.monotonic()

    def next_ack_delay(self) -> None:
        i = ACK_DELAYS_S.index(self.ack_delay) if self.ack_delay in ACK_DELAYS_S else -1
        self.ack_delay = ACK_DELAYS_S[(i + 1) % len(ACK_DELAYS_S)]

    def read(self, n, timeout):
        data = self.inner.read(n, timeout)
        self.received += data
        if data:
            self.t_last = time.monotonic()
        return data

    def flush_input(self):
        self.inner.flush_input()


@dataclass
class Job:
    """Заданная доза: ждём кран → отправляем (перебирая коды) → налив → закрытие."""
    liters: Decimal
    price: Decimal
    codes: list[int]                    # ещё не испробованные коды
    until: float                        # до какого времени ждать крана / ответа колонки
    phase: str = "lift"                 # lift | trying | fueling
    hose: int = 0
    code: int | None = None
    tried: list[int] = field(default_factory=list)
    total_before: Decimal | None = None
    stopping: bool = False
    search: bool = True                 # перебирать коды, если первый не подошёл


@dataclass(frozen=True)
class PumpView:
    """Снимок ТРК для окна."""
    addr: int
    online: bool
    status: str
    state: str
    hose: int
    volume: Decimal
    price: Decimal
    amount: Decimal
    error: str
    extended: bool | None               # None — формат ещё не известен
    codes: dict[int, int]
    totals: dict[int, Decimal]
    busy: bool                          # идёт наша доза (ожидание крана, подбор, налив)
    message: str


class Pump:
    def __init__(self, tester: "Tester", addr: int, drv: LineDriver):
        self.tester, self.addr, self.drv = tester, addr, drv
        self.sd = drv._side(addr)
        self.job: Job | None = None
        drv.on_ack_lost = self._ack_lost
        self.codes: dict[int, int] = {}     # рукав → найденный код топлива
        self.controlled = False             # C1 «взять на управление» уже отправлена
        self.message = ""
        self.next_poll = 0.0
        self.fills_seen, self.fill_at = 0, 0.0      # когда в последний раз приходили данные налива

    # ---------- вспомогательное ----------

    def say(self, text: str, kind: str = "info") -> None:
        self.message = text
        self.tester.emit(kind, f"ТРК {self.addr}: {text}")

    def _ack_lost(self, text: str) -> None:
        self.say(f"повторяет «{text}» и не принимает подтверждения — статус за этим сообщением не виден. Проверьте "
                 "стоп-биты (7E1 / 7E2), согласование и смещение линии, нет ли на линии второй программы", "error")

    def view(self) -> PumpView:
        sd, job = self.sd, self.job
        state = STATUS_TEXT.get(sd.status, f"статус {sd.status}")
        if not sd.online:
            state = "нет связи"
        elif job and job.phase == "lift":
            state = "снимите кран"
        elif job and job.phase == "trying":
            state = f"проверяю код {job.code}"
        elif sd.status == "3" and sd.volume > 0:
            state = "налив"
        return PumpView(self.addr, sd.online, sd.status, state, sd.hose_up, sd.volume, sd.price,
                        money(sd.volume * sd.price), "" if sd.error in ("", "00") else sd.error,
                        self.drv.extended if self.drv.format_known or not self.drv.auto_format else None,
                        dict(self.codes), dict(sd.totals), job is not None, self.message)

    def query(self) -> None:
        """Статус и данные последнего отпуска — только чтение. Без ответа на S колонка всё равно на связи:
        статус она пришлёт сама при первом изменении или после команды C1."""
        try:
            self.drv._ask(self.addr, "S", "s", "статус")
        except ProtocolError as e:
            if not self.sd.online:
                raise
            if not self.sd.status and self.drv.ack_tried < len(ACK_DELAYS_S):
                self.say(f"на связи, но статус не сообщила: {e}. Снимите и повесьте кран "
                         "или нажмите «Взять на управление»")
        try:
            self.drv._ask(self.addr, "D", "d", "данные отпуска")
        except ProtocolError:
            pass                            # колонка ещё ничего не отпускала

    def read_totals(self, hoses) -> None:
        for h in hoses:
            try:
                self.sd.totals[h] = self.drv.totals(self.addr * 10 + h).volume
            except ProtocolError:
                continue

    def _total(self, hose: int) -> Decimal | None:
        try:
            return self.drv.totals(self.addr * 10 + hose).volume
        except ProtocolError:
            return None

    # ---------- действия пользователя ----------

    def start(self, liters: Decimal, price: Decimal, code: int | None = None, search: bool = True,
              price_decimals: int = 2, extended: bool | None = None) -> None:
        """Задать дозу. code — с какого кода начать (None — найденный ранее или номер рукава);
        extended — формат протокола колонки (None — узнан по её ответам)."""
        if self.job:
            raise Rejected("доза уже задана — сначала «Стоп»")
        if not self.sd.online:
            raise Rejected("нет связи с ТРК")
        if self.sd.status == "4":
            raise Rejected("прошлый отпуск не закрыт — нажмите «Закрыть отпуск»")
        if self.sd.status == "3":
            raise Rejected("на колонке уже есть доза, заданная не этой программой")
        if self.sd.status == "0":
            raise Rejected("колонка заблокирована — нажмите «Взять на управление»")
        if liters <= 0 or price <= 0:
            raise Rejected("доза и цена должны быть больше нуля")
        self.drv.pdec = price_decimals
        self.drv.auto_format = extended is None
        if extended is not None:
            self.drv.extended = extended
        self.drv.dose_text(liters, price, 0)            # проверка формата до команд на линию
        self.job = Job(liters, price, [] if code is None else [code], self.tester.clock() + LIFT_WAIT_S,
                       search=search)
        if not self.sd.status:              # колонка молчит о состоянии — C1 заставляет её сообщить (как при включении)
            try:
                self.unblock()
            except ProtocolError:
                self.job = None
                raise
        if self.sd.status != "2":
            self.say("снимите кран — доза уйдёт сразу после снятия")

    def stop(self) -> None:
        """Остановить: снять ожидание, сбросить дозу или прервать налив. Без своей дозы — просто блокировка C0."""
        job = self.job
        if job and job.phase == "lift":
            self.job = None
            self.say("отменено")
            return
        if job:
            job.stopping = True
        self.drv._send(self.addr, "C0", "останов")
        self.drv._drain(self.addr)
        self.say("остановлена командой C0")

    def unblock(self) -> None:
        self.drv._send(self.addr, "C1", "разблокировка")
        self.controlled = True
        end = time.monotonic() + ANSWER_WAIT_S
        self.drv._drain(self.addr)
        while self.sd.status in ("", "0") and time.monotonic() < end:
            time.sleep(0.02)
            self.drv._drain(self.addr)
        self.say("взята на управление (C1)" if self.sd.status not in ("", "0")
                 else "команда C1 принята, но колонка не сообщила о готовности")

    def close_fill(self) -> None:
        """Закрыть чужой незакрытый отпуск (остался от другой программы или после обрыва)."""
        if self.job:
            raise Rejected("идёт налив этой программы — она закроет его сама")
        if self.sd.status == "3":
            raise Rejected("на колонке активная доза — сначала «Стоп»")
        res = self.drv.finish(self.addr * 10 + (self.sd.d_hose or 1))
        self.say(f"отпуск закрыт: {res.volume} л", "result")

    # ---------- шаг опроса ----------

    def tick(self) -> None:
        now = self.tester.clock()
        if not self.sd.online and now < self.next_poll and not (self.job and self.job.stopping):
            return
        was = self.sd.online
        try:
            self.drv._drain(self.addr)
            self.sd.online = True
            if not was:
                self.say("связь восстановлена")
                self.query()
            if self.sd.status == "3":
                self._live(now)
            if self.job:
                self._job(now)
        except Rejected as e:
            self._drop(str(e))
        except ProtocolError as e:
            self.next_poll = now + OFFLINE_POLL_S
            if not self.sd.online and was:
                text = "нет связи"
                if self.job and self.job.phase == "fueling":
                    text += " во время налива! Остановите колонку вручную"
                self.say(text, "error")
            elif self.sd.online:
                self.say(str(e), "error")

    def _live(self, now: float) -> None:
        """Литры во время налива: если колонка не присылает их сама — запросить."""
        if self.drv.fills == self.fills_seen and now - self.fill_at >= LIVE_POLL_S:
            try:
                self.drv._send(self.addr, "D", "данные налива")
                self.drv._drain(self.addr)
            except ProtocolError:
                if not self.sd.online:
                    raise
            self.fill_at = now
        if self.drv.fills != self.fills_seen:
            self.fills_seen, self.fill_at = self.drv.fills, now

    def _job(self, now: float) -> None:
        job, sd = self.job, self.sd
        if job.phase == "lift":
            if sd.status == "2" and sd.hose_up:
                self._lifted(job, now)
            elif now >= job.until:
                self.job = None
                self.say("кран не сняли за минуту — доза отменена", "error")
        elif job.phase == "trying":
            if job.stopping and sd.volume > 0:  # «Стоп» пришёлся на начало налива — закрыть как налив
                self._accepted(job)
            elif job.stopping:
                self._drop("подбор остановлен")
            elif sd.status == "3":
                self._accepted(job)
            elif sd.status == "0":
                self._drop(f"колонка заблокировалась после кода {job.code} — доза отменена")
            elif sd.status != "2" or sd.hose_up != job.hose:
                self._drop("кран повешен или сменился — доза отменена")
            elif now >= job.until:
                self._next_code(job, now)
        elif sd.status in ("4", "0"):
            self._finish(job)
        elif sd.status in ("1", "2"):       # колонка сама закрыла транзакцию
            self._finish(job)
        elif job.stopping:
            self.drv._send(self.addr, "C0", "останов")          # колонка ещё не остановилась — повторить

    def _lifted(self, job: Job, now: float) -> None:
        job.hose = self.sd.hose_up
        first = job.codes[0] if job.codes else self.codes.get(job.hose, min(job.hose, 9))
        rest = [c for c in (*range(1, 10), 0) if c != first] if job.search else []
        job.codes = [first, *rest]
        if not self.controlled:
            self.drv._send(self.addr, "C1", "взять колонку на управление")
            self.controlled = True
            self.drv._drain(self.addr)
        job.total_before = self._total(job.hose)
        job.phase = "trying"
        self._next_code(job, now)

    def _next_code(self, job: Job, now: float) -> None:
        if not job.codes:
            tried = ", ".join(map(str, job.tried))
            hint = ("Проверьте формат цены (знаков после запятой) и протокол колонки (P12)" if len(job.tried) > 1
                    else "Включите подбор кода топлива")
            self._drop(f"колонка не приняла дозу, проверены коды: {tried}. {hint}")
            return
        code = job.codes.pop(0)
        job.code = code
        job.tried.append(code)
        sd = self.sd
        sd.preset_hose, sd.wait_zero = job.hose, True
        self.drv.old_fill = self.drv.last_fill
        sd.volume = sd.amount = Decimal(0)
        sd.price = job.price
        self.tester.emit("info", f"ТРК {self.addr}: рукав {job.hose}, доза {job.liters} л, код топлива {code}")
        job.until = now + ACCEPT_WAIT_S
        self.drv._send(self.addr, self.drv.dose_text(job.liters, job.price, code), "доза")

    def _accepted(self, job: Job) -> None:
        job.phase = "fueling"
        self.codes[job.hose] = job.code
        self.say(f"доза принята, код топлива рукава {job.hose} — {job.code}", "result")

    def _drop(self, why: str) -> None:
        """Отказаться от дозы. Если она уже уходила на колонку — сбросить (C0, C1), чтобы не сработала с опозданием."""
        job, self.job = self.job, None
        if job and job.tried:
            try:
                self.drv.cancel(self.addr * 10 + job.hose)
            except ProtocolError as e:
                why += f". Сбросить дозу не удалось: {e}"
        self.say(why, "error")

    def _finish(self, job: Job) -> None:
        res = self.drv.finish(self.addr * 10 + job.hose)
        self.job = None
        after = self._total(job.hose)
        moved = None if after is None or job.total_before is None else after - job.total_before
        if moved == 0 and res.volume:           # налива не было, а D отдаёт цифры прошлого отпуска
            self.sd.volume = Decimal(0)
            self.say("доза снята, топливо не отпускалось", "result")
            return
        text = f"налив окончен: {res.volume} л из {job.liters}, сумма {res.amount}"
        if moved is not None:
            text += f"; по суммарнику {moved} л"
        self.say(text, "result")


class Tester:
    """Линия с колонками PDE. Все методы вызываются из одного потока (см. Worker)."""

    def __init__(self, transport: Transport, settings: LineSettings, clock: Callable[[], float] = time.monotonic):
        self.t = TapTransport(transport)
        self.s = settings
        self.clock = clock
        self.pumps: dict[int, Pump] = {}
        self.known_codes: dict[tuple[int, int], int] = {}
        self.scan_left: list[int] = []
        self.scan_total = 0
        self.scan_noise: list[int] = []
        self.turn = 0                       # чья очередь из неналивающих, пока идёт налив
        self.on_event: Callable[[str, str], None] = lambda kind, text: None

    def emit(self, kind: str, text: str) -> None:
        self.on_event(kind, text)

    @property
    def scanning(self) -> bool:
        return bool(self.scan_left)

    # ---------- поиск ----------

    def start_scan(self, first: int = ADDR_MIN, last: int = ADDR_MAX) -> None:
        if any(p.job for p in self.pumps.values()):
            raise Rejected("идёт налив или подбор кода — поиск после его окончания")
        if not ADDR_MIN <= first <= last <= ADDR_MAX:
            raise Rejected(f"адреса — от {ADDR_MIN} до {ADDR_MAX}")
        self._remember()
        self.pumps = {}
        self.scan_left = list(range(first, last + 1))
        self.scan_total, self.scan_noise = len(self.scan_left), []
        self.emit("info", f"поиск ТРК: адреса {first}–{last}")

    def stop_scan(self) -> None:
        if self.scan_left:
            self.scan_left = []
            self._scan_done("поиск прерван")

    def _remember(self) -> None:
        for a, p in self.pumps.items():
            self.known_codes.update({(a, h): c for h, c in p.codes.items()})

    def _scan_step(self) -> None:
        addr = self.scan_left[0]
        drv = LineDriver(self.t, self.s)
        try:
            found = self._probe(drv, addr)
        except Exception:                   # канал пропал — не считать адрес пройденным
            self.scan_left = []
            raise
        self.scan_left.pop(0)
        if found:
            pump = Pump(self, addr, drv)
            pump.sd.online = True
            pump.codes = {h: c for (a, h), c in self.known_codes.items() if a == addr}
            self.pumps[addr] = pump
            try:
                pump.query()
            except ProtocolError as e:
                pump.say(f"отвечает на опрос, но не сообщает состояние: {e}", "error")
            self.emit("result", f"найдена ТРК {addr}: {pump.view().state}")
        elif self.t.received and bytes(self.t.received) != self.t.last_sent:
            self.scan_noise.append(addr)
        if not self.scan_left:
            self._scan_done("поиск окончен")

    def _probe(self, drv: LineDriver, addr: int) -> bool:
        """Есть ли колонка по адресу: две попытки ENQ, принимается любой целый кадр с этим адресом."""
        for _ in range(2):
            self.t.flush_input()
            self.t.write(encode_ctrl(addr, ENQ))
            try:
                _, f, err = drv._read_frame(self.s.timeout)
            except ProtocolError:
                continue
            if f is None or f.trk != addr:
                continue
            if f.ctrl == CAN:
                return True
            if f.ctrl is None:
                if not err:
                    self.t.write(encode_ctrl(addr, ACK))
                    drv._absorb(addr, f.text)
                return True
        return False

    def _scan_done(self, what: str) -> None:
        found = ", ".join(map(str, self.pumps)) or "нет"
        self.emit("result", f"{what}. Найдены ТРК: {found}")
        if self.scan_noise:
            self.emit("error", "неразборчивый ответ на адресах " + ", ".join(map(str, self.scan_noise))
                      + " — проверьте скорость, чётность, полярность A/B и нет ли двух ТРК с одним адресом")
        elif not self.pumps and what == "поиск окончен":
            self.emit("error", "никто не ответил — проверьте порт, скорость, питание колонок и полярность A/B")

    # ---------- шаг ----------

    def tick(self) -> None:
        if self.scan_left:
            self._scan_step()
            return
        pumps = list(self.pumps.values())
        busy = [p for p in pumps if p.sd.online and (p.sd.status == "3" or p.job and p.job.phase != "lift")]
        rest = [p for p in pumps if p not in busy]
        if busy and rest:                   # налив — на каждом шаге, остальные по одной: иначе отсчёт идёт рывками
            self.turn = (self.turn + 1) % len(rest)
            rest = [rest[self.turn]]
        for p in busy + rest:
            p.tick()

    def control_all(self) -> None:
        """C1 всем, чьё состояние неизвестно или «заблокирована»/«ожидание»; начатые отпуски не трогать."""
        for p in self.pumps.values():
            if p.job or p.sd.status in ("2", "3", "4"):
                continue
            try:
                p.unblock()
            except ProtocolError as e:
                p.say(f"не взята на управление: {e}", "error")

    def stop_all(self) -> None:
        """Остановить всё, чем управляет программа; сбой на одной ТРК не мешает остановить остальные."""
        self.stop_scan()
        for p in self.pumps.values():
            try:
                p.stop()
            except ProtocolError as e:
                p.say(f"ОСТАНОВИТЬ НЕ УДАЛОСЬ: {e}. Остановите колонку вручную", "error")

    def release(self) -> None:
        """Перед отключением: не оставить на колонках свою дозу."""
        for p in self.pumps.values():
            if not p.job:
                continue
            try:
                p.stop()
                if p.job:
                    p.drv._drain(p.addr)
                    if p.job.phase == "fueling":
                        p._finish(p.job)
                    else:
                        p._drop("доза сброшена при отключении")
            except ProtocolError as e:
                p.say(f"при отключении остановить не удалось: {e}. Проверьте колонку", "error")


class Worker(threading.Thread):
    """Поток обмена: выполняет команды окна и шаги Tester. Порт трогает только он."""

    def __init__(self, tester: Tester, on_views: Callable[[list[PumpView], int, int], None],
                 on_closed: Callable[[str], None]):
        super().__init__(name="pdetest", daemon=True)
        self.tester, self.on_views, self.on_closed = tester, on_views, on_closed
        self._queue: list[tuple[Callable[[], None], bool]] = []
        self._lock = threading.Lock()
        self._quit = threading.Event()

    def post(self, fn: Callable[[], None], urgent: bool = False) -> None:
        """urgent («Стоп») — обычные команды, нажатые раньше и ещё не выполненные, отбрасываются."""
        with self._lock:
            if urgent:
                self._queue = [q for q in self._queue if q[1]]
            self._queue.append((fn, urgent))

    def quit(self) -> None:
        self._quit.set()

    def _commands(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    return
                fn, _ = self._queue.pop(0)
            try:
                fn()
            except (Rejected, ProtocolError) as e:
                self.tester.emit("error", str(e))

    def run(self) -> None:
        t, why = self.tester, ""
        try:
            t.t.open()
            while not self._quit.is_set():
                self._commands()
                t.tick()
                done = t.scan_total - len(t.scan_left)
                self.on_views([p.view() for p in t.pumps.values()], done, t.scan_total)
                self._quit.wait(0.0 if t.scanning else 0.05)
            t.release()
        except Exception as e:  # noqa: BLE001 — выдернули адаптер, порт занят: показать и отключиться
            traceback.print_exc()
            why = f"связь прервана: {e}"
            if any(p.job and p.job.phase != "lift" for p in t.pumps.values()):
                why += ". На колонке могла остаться доза — проверьте её"
        finally:
            try:
                t.t.close()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            self.on_closed(why)
