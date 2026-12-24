"""Стенд тестера: станция на имитаторах + настоящее рабочее место (offscreen), искусственные часы, обрыв связи,
подмена вопросов, перехват исключений. Программа не меняется: всё подкручивается снаружи, а `close()` возвращает
всё как было (тема, подмены классов Qt, перехватчики) — стенд безопасен рядом с другими тестами.

Воспроизводимость: единственный источник случайности — `Harness.rng` (`random.Random(seed)`); время — только
`Harness.clock` (искусственные часы станции, имитаторов и окна); операции окна всегда доводятся до конца (`wait_idle`)
до следующего опроса, так что поток операций не гоняется с основным потоком."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")   # без экрана; настоящие окна и COM-порты не нужны

import random
import shutil
import sys
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QEvent
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from ..controller import Journal, Station, default_config
from ..emulator import PdeLineEmulator
from ..protocols.common import ProtocolError, State
from ..stationcfg import migrate, runtime
from ..ui import basisdialog, mainmenu, orderdialog, theme
from ..ui.mainmenu import DEMO_ADMIN, DEMO_CASHIER, MainMenu, demo_session
from ..ui.workstation import Workstation
from . import rules
from .draws import StepRng
from .rules import Finding

STEP = 0.25                  # шаг опроса станции, с (как poll_interval)
TICK_EVERY = 2              # окно обновляется раз в 2 опроса = 0,5 с, как его таймер
WAIT_LIMIT = 10.0           # дольше операции окна не ждём — это зависание (правило 1), реальные секунды
SIZE = (1280, 1024)         # размер окна при прогоне; правило 8 проверяет, что меньше и не нужно

# цены с копейками (ловят ошибки округления): одна цена на марку, иначе перевод конфига ругается
PRICES = {"АИ-92": "61.57", "АИ-95": "69.43", "ДТ": "74.91"}
# команды драйверов, которые адресуются рукаву: при обрыве связи все они не доходят до колонки
DRIVER_CALLS = ("poll", "set_price", "preset", "authorize", "start", "stop", "resume", "cancel", "finish", "totals")
SHIFT_CALLS = ("preset", "authorize")      # доза в колонку: при закрытой смене — нарушение правила 11(а)


FONT_FILES = ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf", "consola.ttf", "consolab.ttf")


class Clock:
    """Искусственные часы: время идёт только когда `advance` его двигает."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


# ---------- конфигурации ----------

def _nz(addr: int, pump: int, number: int, fuel: str) -> dict:
    return {"addr": addr, "pump": pump, "number": number, "fuel": fuel, "price": PRICES[fuel]}


def _azt_line(name: str, nozzles: list[dict]) -> dict:
    return {"name": name, "protocol": "topaz20", "port": "emulator", "baudrate": 4800, "bytesize": 7, "parity": "E",
            "stopbits": 2, "currency_decimals": 2, "emulator_flow": "1.5", "nozzles": nozzles}


def _iskra_line(name: str, nozzles: list[dict]) -> dict:
    return {"name": name, "protocol": "iskra", "port": "emulator", "baudrate": 9600, "bytesize": 8, "parity": "N",
            "stopbits": 1, "emulator_flow": "1.5", "nozzles": nozzles}


def _pde_line(name: str, nozzles: list[dict]) -> dict:
    return {"name": name, "protocol": "pde", "port": "emulator", "baudrate": 9600, "bytesize": 7, "parity": "E",
            "stopbits": 2, "timeout": 0.1, "currency_decimals": 2, "emulator_flow": "1.5",
            "pde_accept_wait": 0.2, "nozzles": nozzles}


def _livny_line(name: str, nozzles: list[dict]) -> dict:
    return {"name": name, "protocol": "livny", "port": "emulator", "baudrate": 4800, "bytesize": 8, "parity": "S",
            "stopbits": 1, "timeout": 0.3, "emulator_flow": "1.5", "nozzles": nozzles}


def _base() -> dict:
    cfg = default_config()
    for name, kind in (("наличные", "cash"), ("банковская карта", "cashless"), ("технологический отпуск", "cash")):
        cfg["payments"][name]["kind"] = kind        # иначе перевод конфига ругается на «вид не задан»
    # касса-эмулятор: у карты — выбор ЧЕК / БЕЗ ЧЕКА, у наличных чек сразу; состояние ККТ — в папке стенда (_start)
    cfg["payments"]["банковская карта"]["allow_no_receipt"] = True
    cfg["payments"]["банковская карта"]["close_timeout"] = 5       # недолив по карте закрывает и оператор, и программа
    cfg["legal_entities"] = [{"code": 1, "name": "ООО «Стенд»", "inn": "7400000000", "tax_system": "ОСН"}]
    cfg["kassa"] = {"driver": "emul", "legal_entity": 1, "timeout": 5, "status_every": 3600}
    return cfg


def demo_config() -> dict:
    """АЗТ 2.0 (ТРК 1, 2) + Искра (ТРК 3) — `default_config()` с ценами с копейками."""
    cfg = _base()
    for line in cfg["lines"]:
        for n in line["nozzles"]:
            n["price"] = PRICES[n["fuel"]]
    return cfg


def pde_config() -> dict:
    """PDE: 2 стороны (ТРК 1, 2) по 2 рукава."""
    cfg = _base()
    cfg["lines"] = [_pde_line("Линия PDE", [
        _nz(11, 1, 1, "АИ-92"), _nz(12, 1, 2, "АИ-95"), _nz(21, 2, 1, "ДТ"), _nz(22, 2, 2, "АИ-92")])]
    return cfg


def multi_config() -> dict:
    """АЗТ (ТРК 1, 2) + Искра (ТРК 3, 4) + PDE (ТРК 5, 6, 7): 7 постов."""
    cfg = _base()
    cfg["lines"] = [
        _azt_line("Линия 1 — АЗТ 2.0", [_nz(1, 1, 1, "АИ-92"), _nz(2, 1, 2, "АИ-95"), _nz(3, 2, 1, "АИ-92"),
                                         _nz(4, 2, 2, "ДТ")]),
        _iskra_line("Линия 2 — Искра", [_nz(1, 3, 1, "АИ-95"), _nz(2, 3, 2, "ДТ"), _nz(3, 4, 1, "АИ-92"),
                                         _nz(4, 4, 2, "АИ-95")]),
        _pde_line("Линия 3 — PDE", [_nz(11, 5, 1, "АИ-92"), _nz(12, 5, 2, "АИ-95"), _nz(21, 6, 1, "ДТ"),
                                    _nz(22, 6, 2, "АИ-92"), _nz(31, 7, 1, "АИ-95"), _nz(32, 7, 2, "ДТ")]),
    ]
    return cfg


def livny_config() -> dict:
    """«Ливны» (Ливенка, КУП): 2 ТРК по 2 пистолета; адреса 1…4 — как в журнале настоящей АЗС."""
    cfg = _base()
    cfg["lines"] = [_livny_line("Линия Ливенка", [
        _nz(4, 1, 1, "АИ-92"), _nz(1, 1, 2, "АИ-95"), _nz(3, 2, 1, "АИ-92"), _nz(2, 2, 2, "ДТ")])]
    return cfg


CONFIGS = {"demo": demo_config, "pde": pde_config, "multi": multi_config, "livny": livny_config}


class _StderrWatch:
    """stderr на время прогона: всё пересылается в настоящий stderr, а traceback ошибки операции окна (программа
    печатает его и показывает красным, но исключения не бросает) становится находкой правила 1. Буфер — под замком
    (пишут и потоки); недописанный хвост дочищается в flush_pending()."""

    MARK = "Traceback (most recent call last)"

    def __init__(self, real, add_error) -> None:
        self.real, self.original, self.add_error = real, real, add_error
        self.lock = threading.Lock()
        self.buf: list[str] = []

    def write(self, s) -> int:
        try:
            self.real.write(s)
        except Exception:  # noqa: BLE001 — настоящий stderr закрыт и т. п.
            pass
        with self.lock:
            self.buf.append(s)
            text = "".join(self.buf)
            if self.MARK not in text:
                if "\n" in s:
                    self.buf.clear()
                return len(s)
            lines = text.rstrip("\n").split("\n")
            # traceback печатается кусками; он кончился, когда пришла строка исключения — первая без отступа
            if text.endswith("\n") and len(lines) >= 2 and not lines[-1].startswith((" ", "Traceback")):
                self._report(text, lines[-1])
        return len(s)

    def _report(self, text: str, last: str) -> None:
        self.buf.clear()
        self.add_error(Finding(1, f"Ошибка в операции (traceback в stderr): {last}", {"traceback": text}))

    def flush_pending(self) -> None:
        with self.lock:
            text = "".join(self.buf)
            if self.MARK in text:
                last = [ln for ln in text.split("\n") if ln.strip()][-1]
                self._report(text, last)
            self.buf.clear()

    def flush(self) -> None:
        try:
            self.real.flush()
        except Exception:  # noqa: BLE001
            pass

    def __getattr__(self, name):                     # encoding, isatty и прочее — от настоящего stderr
        return getattr(self.real, name)


class Watchdog(threading.Thread):
    """Сторож главного потока: шаг, не завершившийся за `limit` секунд, — находка «зависание» с трассировкой
    главного потока (где он завис) и вызов `on_hang(finding)`. Работает в своём потоке и ничего не трогает в Qt."""

    def __init__(self, limit: float, on_hang) -> None:
        super().__init__(name="monkey-watchdog", daemon=True)
        self.limit, self.on_hang = limit, on_hang
        self.main_id = threading.main_thread().ident
        self.label, self.since, self.fired, self.stop_flag = "", None, False, threading.Event()

    def arm(self, label: str) -> None:
        self.label, self.fired, self.since = label, False, time.monotonic()

    def disarm(self) -> None:
        self.since = None

    def run(self) -> None:
        while not self.stop_flag.wait(min(0.05, self.limit / 4)):
            since = self.since
            if since is None or self.fired or time.monotonic() - since < self.limit:
                continue
            self.fired = True
            frame = sys._current_frames().get(self.main_id)
            where = "".join(traceback.format_stack(frame)) if frame is not None else "(нет кадра)"
            self.on_hang(Finding(1, f"Зависание: {self.label} не завершился за {self.limit:g} с",
                                 {"traceback": where, "limit_s": self.limit}))

    def stop(self) -> None:
        self.stop_flag.set()


class Harness:
    def __init__(self, config_name: str, seed: int, large: bool = False, dark: bool = False,
                 size: tuple[int, int] = SIZE):
        if config_name not in CONFIGS:
            raise KeyError(f"нет конфигурации «{config_name}»: {', '.join(CONFIGS)}")
        self._closed = False
        self.config_name, self.seed, self.large, self.dark = config_name, seed, large, dark
        self.size = size
        self.rng = StepRng(seed)
        self.clock = Clock()
        self.errors: list[Finding] = []          # находки правила 1, ждущие отдачи (rules.check_exceptions)
        self._errors_lock = threading.Lock()     # пишут и главный поток, и потоки, и сторож
        self.settings_plan: dict = {"mode": "save"}   # что делать в окне «Параметры системы» (действие кладёт сюда)
        self.answers: list[str] = []             # ответы на вопросы окна («Да»/«Нет») — в журнал шагов
        self.wait_limit = WAIT_LIMIT              # лимит ожидания операций окна, реальные секунды
        self.hung = False                        # операции окна не завершились за лимит
        self.cuts: set[tuple[str, int]] = set()  # (имя линии, адрес рукава) без связи
        self.events: list[Finding] = []          # находки правил 6, 7, 9, сделанные в момент события (rules.check_*)
        self.epochs: list[rules.Epoch] = []      # станции прогона: суммарники и журнал на момент создания (правило 2)
        self.ledger: rules.Ledger | None = None  # журнал текущей станции для правил 2 и 3
        self.bmu_nozzles: dict[tuple[str, int], float] = {}   # рукав -> когда (часы) задана доза «с пульта» (правило 5)
        self.manual_amount_pumps: set[int] = set()       # посты, где тестер сам ввёл сумму/литры аварийного сброса (правила 2, 3)
        self.emergency_real: dict[tuple[str, int], Decimal] = {}   # рукав -> налито на самом деле, введено верно (правило 2)
        # правило 11 (смена)
        self.shift_plan: dict = {}               # ответы окон смены по плану действия (z, open, cash_ok, price…)
        self.shift_info: list[str] = []          # тексты сообщений окна «Смена» (в описание шага)
        self.taint: dict[tuple[int, int], str] = {}               # (ТРК, пистолет) -> действующая причина исключения
        self.shift_dirty: dict[int, dict[tuple[int, int], str]] = {}   # смена -> пистолеты-исключения сверки
        self.shift_rebuilt: set[int] = set()     # смены, посреди которых пересобиралась станция
        self.shift_checked: set[int] = set()     # закрытые смены, уже проверенные правилом 11
        self.orders_at_close: list = []          # заказы, бывшие на постах в момент закрытия смены
        self.shift_rows = {"сверено": 0, "исключено": 0, "смен без сверки": 0}   # итог сверки правила 11 (в отчёт)
        self.tmp = Path(tempfile.mkdtemp(prefix="azsfront-monkey-"))
        self._undo: list = []                    # как вернуть всё на место при close()
        self.app = QApplication.instance()
        if self.app is None:
            self.app = QApplication(["monkey"])
            self.app.setStyle("Fusion")
        try:
            self._start()
        except BaseException:
            self.close()
            raise

    # ---------- подъём ----------

    def _start(self) -> None:
        # тема — только в состоянии модуля: окна (меню, рабочее место) красятся сами; QSS и шрифт всего приложения
        # не трогаем (они перекрашивают все живые окна процесса), а что тронет окно («Ещё» -> тема), вернёт close()
        old_look = dict(theme._state)
        app_font, app_qss = self.app.font(), self.app.styleSheet()

        def undo_look():
            theme._state.clear()
            theme._state.update(old_look)
            if self.app.styleSheet() != app_qss:
                self.app.setStyleSheet(app_qss)
            if self.app.font() != app_font:
                self.app.setFont(app_font)
        self._undo.append(undo_look)
        self._load_fonts()
        theme._state.update(name="dark" if self.dark else "light", large=bool(self.large))
        self._hook_exceptions()
        self._hook_questions()
        self._hook_time()

        raw = CONFIGS[self.config_name]()
        self.config, warns = migrate(raw)
        if "kassa" in self.config:                  # номера ФД переживают пересборку кассы «Параметрами»
            self.config["kassa"]["emul"] = {"state_file": str(self.tmp / "kassa_emul.json")}
        self.warnings = warns
        self.journal = Journal(":memory:")
        station = self._make_station(self.config, self.journal)
        self._open_lines(station)
        old_station = mainmenu.Station
        mainmenu.Station = lambda cfg, journal: self._make_station(cfg, journal)    # «Параметры» не теряют часы
        self._undo.append(lambda: setattr(mainmenu, "Station", old_station))
        self.session = demo_session(self.journal)
        self.menu = MainMenu(station, self.config, self.journal, self.tmp / "config.json", self.warnings,
                             session=self.session)
        self._hook_shift()
        self.menu.shift.ensure_open_demo(station, self.session.full_name, self.session.inn)    # смена открыта
        admin = next(u for u in self.session.store.active() if u.full_name == DEMO_ADMIN)
        self.session.login_trusted(admin.id)        # автопроверка проходит все окна: нужны все права
        self.menu.update_access()
        self._adopted: Workstation | None = None
        self.open_workstation()

    def _hook_shift(self) -> None:
        """Служба смены (на экземпляре): при открытии действующие исключения сверки переходят на новую смену;
        закрытие запоминает заказы на постах (правило 11)."""
        svc = self.menu.shift
        real_open, real_close = svc.open, svc.close

        def opened(*a, **k):
            shift, no_data = real_open(*a, **k)
            rules.taint_open_shift(self, shift.id)
            return shift, no_data

        def closed(*a, **k):
            shift = real_close(*a, **k)
            self.orders_at_close = [n.order for n in self.station.nozzles if n.order is not None]
            return shift
        svc.open, svc.close = opened, closed

    def _load_fonts(self) -> None:
        """У платформы offscreen нет системных шрифтов: все буквы одной ширины и в 2 раза шире настоящих, размеры
        окна (правило 8) выходят неверными. Берём настоящие шрифты программы из системной папки Windows — только на
        время прогона (close() их убирает), чтобы не менять раскладку чужих тестов в том же процессе."""
        if "Segoe UI" in QFontDatabase.families():
            return
        folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        ids = [QFontDatabase.addApplicationFont(str(folder / f)) for f in FONT_FILES if (folder / f).exists()]
        ids = [i for i in ids if i >= 0]
        if ids:
            self._undo.append(lambda: [QFontDatabase.removeApplicationFont(i) for i in ids])

    def _make_station(self, config: dict, journal: Journal) -> Station:
        """Станция на искусственных часах без потока опроса; обрыв связи — защитой драйверов."""
        st = Station(runtime(config), journal, clock=self.clock)
        st.retry_pause = 0
        st.start = lambda: self._open_lines(st)            # «Параметры» зовут start() — потока опроса не будет
        menu = getattr(self, "menu", None)
        cur = menu.shift.current() if menu is not None else None
        if cur is not None:                                # посреди смены: суммарники имитаторов заново (правило 11)
            self.shift_rebuilt.add(cur.id)
        self.epochs.append(rules.make_epoch(self, st))
        self._watch_events(st)
        for line in st.lines:
            for name in DRIVER_CALLS:
                real = getattr(line.driver, name, None)
                if real is None:
                    continue

                def guarded(addr, *a, _real=real, _line=line, _name=name, **kw):
                    if _name in SHIFT_CALLS:
                        self._order_while_closed(_line, addr, _name)
                    if (_line.name, addr) in self.cuts:
                        raise ProtocolError("нет ответа от колонки (обрыв связи)")
                    return _real(addr, *a, **kw)
                setattr(line.driver, name, guarded)
        return st

    def _order_while_closed(self, line, addr: int, call: str) -> None:
        """Правило 11(а) в момент команды: доза уходит в колонку при закрытой смене (сценарная продажа проходит
        заказ -> налив -> журнал за один шаг, и проверка в конце шага её бы не увидела). Зовут и рабочие потоки."""
        menu = getattr(self, "menu", None)
        if menu is None or menu.shift.current() is not None:
            return
        nz = next((n for n in line.nozzles if n.addr == addr), None)
        pump, number = (nz.pump, nz.number) if nz is not None else (None, None)
        self.add_event([rules.Finding(11, f"ТРК {pump} пист. {number}: смена закрыта, а команда «{call}» "
                                          f"ушла в колонку", {"pump": pump, "nozzle": number, "call": call})])

    def _watch_events(self, st: Station) -> None:
        """Проверки в момент события: окончание «Стоп все» (правило 6) и «Старт» поста «требует проверки»
        (правило 9) — после них состояние уже меняется, на следующем шаге не проверить."""
        real_stop_all, real_unblock = st.stop_all, st.unblock

        def stop_all():
            try:
                return real_stop_all()
            finally:
                self.add_event(rules.stop_all_findings(self, st))

        def unblock(pump):
            why = rules.start_must_refuse(self, st, pump)
            result = real_unblock(pump)             # отказ — исключение: тогда проверять нечего
            self.add_event(rules.start_findings(pump, why, refused=False))
            return result
        st.stop_all, st.unblock = stop_all, unblock

    def _open_lines(self, st: Station) -> None:
        for line in st.lines:
            line.open()
        st.poll_once()

    def open_workstation(self) -> Workstation:
        """«Управление» из меню (как щелчок по кнопке); окно делается обычным размером и берёт искусственные часы."""
        self.menu._show_workstation()
        self.normalize()
        ws = self.ws
        self.pump_events()
        ws.tick()
        return ws

    def normalize(self) -> None:
        """«Управление» открывает окно на весь экран; тестеру нужен обычный размер (1280×1024)."""
        self.menu.showNormal()
        self.menu.resize(*self.size)
        self.pump_events()

    @property
    def ws(self) -> Workstation | None:
        """Рабочее место сейчас (после «Параметров» меню пересоздаёт его) — всегда на искусственных часах."""
        ws = self.menu.workstation
        if ws is not None and ws is not self._adopted:
            ws.clock = self.clock
            ws.prefs_path = None                  # тема и шрифт не пишутся в data/ui_prefs.json
            ws.timer.stop()                       # обновления — только от тестера (advance), не от реального таймера
            ws._tanks_at = None
            ws.settings = dict(ws.settings, bloknot=str(self.tmp / "bloknot.txt"))   # не data/bloknot.txt
            ws.pdf_dir = str(self.tmp / "pdf")
            self._adopted = ws
        return ws

    @property
    def station(self) -> Station:
        return self.menu.station

    def forward_stderr(self, on: bool) -> None:
        """Пересылать ли stderr программы в настоящий stderr (traceback всё равно попадает в находку)."""
        import io
        w = self._stderr_watch
        if on:
            w.real = w.original
        else:
            w.real = io.StringIO()

    def add_error(self, finding: Finding) -> None:
        with self._errors_lock:
            self.errors.append(finding)

    def add_event(self, findings: list[Finding]) -> None:
        """Находки, сделанные в момент события (пишут и рабочие потоки окна)."""
        with self._errors_lock:
            self.events += findings

    def take_events(self, rule: int) -> list[Finding]:
        with self._errors_lock:
            out = [f for f in self.events if f.rule == rule]
            self.events = [f for f in self.events if f.rule != rule]
        return out

    def take_errors(self) -> list[Finding]:
        """Находки правила 1, накопленные перехватчиками (отдаются один раз); сначала дочищается буфер stderr."""
        if getattr(self, "_stderr_watch", None) is not None:
            self._stderr_watch.flush_pending()
        with self._errors_lock:
            out, self.errors = list(self.errors), []
        return out

    # ---------- перехватчики ----------

    def _hook_exceptions(self) -> None:
        old_sys, old_thr, old_err = sys.excepthook, threading.excepthook, sys.stderr

        def on_exc(kind, value, tb):
            text = "".join(traceback.format_exception(kind, value, tb))
            self.add_error(Finding(1, f"Необработанное исключение: {kind.__name__}: {value}",
                                       {"traceback": text}))

        def on_thread(args):
            text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
            name = args.thread.name if args.thread else "?"
            self.add_error(Finding(1, f"Необработанное исключение в потоке {name}: "
                                          f"{args.exc_type.__name__}: {args.exc_value}", {"traceback": text}))

        watch = self._stderr_watch = _StderrWatch(old_err, self.add_error)

        sys.excepthook, threading.excepthook = on_exc, on_thread
        sys.stderr = watch

        def undo():
            watch.flush_pending()
            sys.excepthook, threading.excepthook, sys.stderr = old_sys, old_thr, old_err
        self._undo.append(undo)

    def _hook_time(self) -> None:
        """Защита от «хвоста щелчка» (0,3 с после открытия окна) меряется по настоящему времени; тестеру нужны
        искусственные часы — иначе ранний щелчок ловится или нет в зависимости от скорости машины."""
        shim = SimpleNamespace(monotonic=self.clock)
        saved = {m: m.time for m in (orderdialog, basisdialog)}
        for m in saved:
            m.time = shim

        def undo():
            for m, t in saved.items():
                m.time = t
        self._undo.append(undo)

    def _drive_settings(self, dlg) -> int:
        """Окно «Параметры системы» (exec подменён): по плану действия — «Сохранить» как есть, со сменой цены
        марки (в таблице марок) или «Отмена»."""
        plan = self.settings_plan
        self.answers.append(f"параметры:{plan.get('mode')}")
        if plan.get("mode") == "price":
            dlg.open_page("fuel")
            page = dlg.pages["fuel"]
            page.table.item(plan.get("row", 0), page.COL_PRICE).setText(plan["price"])
        if plan.get("mode") == "cancel":
            dlg.reject()
        else:
            dlg.save_button.click()
            if getattr(dlg, "saved_live", False):
                dlg.done(1)                          # сохранено и применено, окно открыто — закрыть «принятым»
            elif not dlg.result():
                dlg.ask_discard = lambda: True
                dlg.reject()                         # не сохранилось (ошибка или «Нет» в вопросе) — закрыть
        return int(dlg.result())

    def _hook_questions(self) -> None:
        """Все вопросы окон (QMessageBox и ask_*) отвечаются случайно «Да»/«Нет» из rng — и никогда не блокируют."""
        def answer(what: str) -> bool:
            yes = self.rng.random() < 0.5
            self.answers.append(f"{what}:{'да' if yes else 'нет'}")
            return yes

        def box_exec(box):
            return int(QMessageBox.Yes) if answer("окно") else int(QMessageBox.No)

        def static(kind, reply):
            def fn(*a, **k):
                self.answers.append(f"{kind}")
                return reply() if callable(reply) else reply
            return staticmethod(fn)

        saved = {n: QMessageBox.__dict__.get(n) for n in ("exec", "information", "warning", "critical", "question")}
        QMessageBox.exec = box_exec
        QMessageBox.information = static("информация", QMessageBox.Ok)
        def warning_reply(*a, **k):
            buttons = a[3] if len(a) > 3 else k.get("buttons")
            if buttons is not None and (buttons & QMessageBox.Yes):          # вопрос «Всё равно сохранить?»
                return QMessageBox.Yes if answer("предупреждение") else QMessageBox.No
            return QMessageBox.Ok
        QMessageBox.warning = staticmethod(warning_reply)
        QMessageBox.critical = static("ошибка", QMessageBox.Ok)
        QMessageBox.question = static("вопрос", lambda: QMessageBox.Yes if answer("вопрос") else QMessageBox.No)
        saved_ws = {n: Workstation.__dict__[n] for n in ("ask_cancel", "ask_unverified", "ask_yes", "ask_amount")}
        Workstation.ask_cancel = staticmethod(lambda parent, nz: answer("отмена налива"))
        Workstation.ask_unverified = staticmethod(lambda parent, nz: answer("неподтверждённый"))
        Workstation.ask_yes = staticmethod(lambda parent, text: self.shift_plan["kassa_yes"]   # конец прогона: «Да»
                                           if "kassa_yes" in self.shift_plan else answer("касса"))
        amounts = (None, Decimal("100"), Decimal("5000"), Decimal("10000000"))
        Workstation.ask_amount = staticmethod(lambda parent, text: amounts[self.rng.randrange(len(amounts))])

        from ..ui.pricesdialog import PricesDialog
        from ..ui.shiftpage import ShiftPage
        saved_sp = {n: ShiftPage.__dict__[n] for n in ("ask_open", "ask_open_legacy", "ask_z", "edit_cash", "edit_prices", "info")}
        saved_pd = PricesDialog.__dict__["ask_confirm"]

        def planned(name: str, draw):
            """Ответ окна смены: по плану действия или случайно из rng."""
            return self.shift_plan[name] if name in self.shift_plan else draw()

        def ask_open(parent, session):
            yes = planned("open", lambda: self.rng.random() < 0.9)
            self.answers.append(f"открытие смены:{'да' if yes else 'отмена'}")
            return yes                          # вошедший остаётся прежним: пароль выбранного не вводится

        def ask_open_legacy(parent, by, inn):
            yes = planned("open", lambda: self.rng.random() < 0.9)
            self.answers.append(f"открытие смены:{'да' if yes else 'отмена'}")
            return (by or DEMO_CASHIER, inn) if yes else None

        def ask_z(parent):
            z = planned("z", lambda: "yes" if self.rng.random() < 0.5 else "no")
            self.answers.append("Z-отчёт:" + {"yes": "да", "no": "нет"}.get(z, "отмена"))
            return z

        def edit_prices(parent, menu):
            self._drive_prices(PricesDialog(menu))

        def info(parent, text):
            self.answers.append("смена:сообщение")
            self.shift_info.append(str(text))

        def ask_confirm(parent, lines, warnings):
            yes = planned("confirm", lambda: self.rng.random() < 0.9)
            self.answers.append(f"цены:{'да' if yes else 'нет'}")
            return yes
        ShiftPage.ask_open, ShiftPage.ask_z = staticmethod(ask_open), staticmethod(ask_z)
        ShiftPage.ask_open_legacy = staticmethod(ask_open_legacy)
        ShiftPage.edit_cash = staticmethod(lambda parent, service, config, journal:
                                           self._drive_cash(service, config, journal))
        ShiftPage.edit_prices, ShiftPage.info = staticmethod(edit_prices), staticmethod(info)
        PricesDialog.ask_confirm = staticmethod(ask_confirm)

        def dialog_exec(dlg):
            """Любое модальное окно закрывается сразу: настройки — по плану, остальные — случайно «принять» /
            «отклонить» из rng. Вложенного цикла событий, который мог бы повиснуть, нет."""
            from ..ui.settings.window import SettingsWindow
            if isinstance(dlg, SettingsWindow):
                return self._drive_settings(dlg)
            yes = answer(f"диалог {type(dlg).__name__}")
            dlg.accept() if yes else dlg.reject()
            return int(QDialog.Accepted if yes else QDialog.Rejected)
        saved_dlg = QDialog.__dict__.get("exec")
        QDialog.exec = dialog_exec

        def undo():
            if saved_dlg is not None:
                QDialog.exec = saved_dlg
            else:
                try:
                    delattr(QDialog, "exec")                # exec не был в __dict__ класса: убрать подмену
                except AttributeError:
                    pass
            for n, v in saved.items():
                if v is None:
                    try:
                        delattr(QMessageBox, n)
                    except AttributeError:
                        pass
                else:
                    setattr(QMessageBox, n, v)
            for n, v in saved_ws.items():
                setattr(Workstation, n, v)
            for n, v in saved_sp.items():
                setattr(ShiftPage, n, v)
            PricesDialog.ask_confirm = saved_pd
        self._undo.append(undo)

    # ---------- окна смены ----------

    def _drive_cash(self, service, config: dict, journal) -> bool:
        """«Движение наличных» без exec: случайные суммы — иногда сдано больше, чем поступило (окно должно отказать);
        план `cash_ok` — верный ввод (сдано 0). Возвращает, записано ли."""
        from ..protocols.common import money
        from ..shift.cash import cash_summary
        from ..ui.cashdialog import CashDialog
        dlg = CashDialog(service, config, journal)
        try:
            if dlg.shift is None:
                self.answers.append("наличные:смена закрыта")
                return False
            ok = bool(self.shift_plan.get("cash_ok"))
            dlg.extra.setText("" if ok else self.rng.choice(["", "0", "150", "1000,50"]))
            dlg.cash_in.setText("" if ok else self.rng.choice(["", "0", "500"]))
            over = not ok and self.rng.random() < 0.2
            share = Decimal(0) if ok else Decimal(self.rng.choice(["0", "0.5", "1"]))
            try:
                received = cash_summary(dlg.config, dlg.fills, dlg.prev, dlg.movement()).received
            except ValueError:
                received = Decimal(0)
            to_bank = max(Decimal(0), money(received * share))
            if over:
                to_bank = max(Decimal(0), received) + self.rng.randint(1, 1000)
            dlg.to_bank.setText(f"{to_bank:.2f}".replace(".", ","))
            dlg.btn_save.click()
            saved = dlg.result() == QDialog.Accepted
            self.answers.append("наличные:" + ("записано" if saved else "отказ: " + dlg.error_label.text()))
            if not saved:
                dlg.reject()
            return saved
        finally:
            dlg.deleteLater()

    def _drive_prices(self, dlg) -> None:
        """«Цены ГСМ» без exec: новая цена у топлива по плану (`price_row`, `price`), «СОХРАНИТЬ», ожидание
        рассылки на ТРК (рабочий поток окна ждёт связи до BROADCAST_WAIT_S), «ЗАКРЫТЬ»."""
        try:
            plan = self.shift_plan
            if "price" in plan and dlg.table.rowCount():
                dlg.table.item(plan.get("price_row", 0) % dlg.table.rowCount(), 2).setText(plan["price"])
            dlg.save()
            end = time.monotonic() + self.wait_limit + dlg.BROADCAST_WAIT_S
            while dlg.busy and time.monotonic() < end:
                self.pump_events()
                time.sleep(0.005)
            if dlg.busy:
                self.hung = True
                self.add_error(Finding(1, "Зависание: рассылка цен на ТРК не завершилась", {}))
                return
            text = " ".join((dlg.error_label.text() or dlg.result_label.text()).split())
            self.answers.append(f"цены:{text}")
            self.shift_info.append(text)
            dlg.reject()
        finally:
            dlg.deleteLater()

    # ---------- время ----------

    def pump_events(self) -> None:
        QApplication.processEvents()

    def _flush_deleted(self) -> None:
        """deleteLater() исполняется только в цикле событий; без этого закрытые окна копятся и всё замедляется."""
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        QApplication.processEvents()

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Дождаться операций окна (все три исполнителя) и обработать события Qt. False — зависание: находка
        правила 1 записана, стенд помечен `hung` (прогон надо остановить)."""
        timeout = self.wait_limit if timeout is None else timeout
        ws = self.ws
        if ws is not None and not self.hung:
            for pool in (ws._stop_pool, ws._post_stop_pool, ws._pool):
                try:
                    pool.submit(lambda: None).result(timeout=timeout)
                except FutureTimeout:
                    self.hung = True
                    self.add_error(Finding(1, f"Зависание: операции рабочего места не завершились за "
                                                  f"{timeout:g} с", {"limit_s": timeout}))
                    break
                except RuntimeError:        # исполнитель остановлен (окно закрывается) — ждать нечего
                    pass
        self.pump_events()
        menu = getattr(self, "menu", None)
        kassa = menu.kassa if menu is not None else None
        for _ in range(3):                          # чек -> событие окну -> опрос состояния кассы
            if kassa is None or self.hung:
                break
            if not kassa.wait_idle(timeout):
                self.hung = True
                self.add_error(Finding(1, f"Зависание: касса не ответила за {timeout:g} с", {"limit_s": timeout}))
                break
            self.pump_events()
        return not self.hung

    def advance(self, seconds: float) -> None:
        """Прокрутить искусственные часы: опрос станции каждые 0,25 с, обновление окна каждые 0,5 с.
        Операции окна перед каждым опросом доведены до конца — порядок событий не зависит от потоков."""
        n = max(1, round(seconds / STEP))
        if not self.wait_idle():                    # операции ставят только жесты, а они уже дождались; здесь — страховка
            return
        for i in range(n):
            self.clock.t += STEP
            self.station.poll_once()
            self.pump_events()
            ws = self.ws
            if ws is not None and (i % TICK_EVERY == TICK_EVERY - 1 or i == n - 1):
                ws.tick()
        self.wait_idle()

    # ---------- обрыв связи ----------

    def _targets(self, pump: int, nozzle: int | None):
        return [(n.line.name, n.addr) for n in self.station.nozzles
                if n.pump == pump and (nozzle is None or n.number == nozzle)]

    def _taint_cut(self, keys: set) -> None:
        """Обрыв во время налива (заказ, доза или налив на колонке) — исключение сверки смены (правило 11)."""
        for nz in self.station.nozzles:
            if rules.key_of(nz) in keys and rules.key_of(nz) not in self.cuts and (
                    nz.order is not None or rules.emu_info(nz).armed or nz.status.state == State.FUELING):
                rules.taint(self, nz, "обрыв связи во время налива")

    def cut(self, pump: int, nozzle: int | None = None) -> None:
        """Обрыв связи с рукавом (nozzle) или со всей колонкой (pump): опрос и команды не доходят."""
        self._taint_cut(set(self._targets(pump, nozzle)))
        self.cuts |= set(self._targets(pump, nozzle))

    def restore(self, pump: int, nozzle: int | None = None) -> None:
        self.cuts -= set(self._targets(pump, nozzle))

    def cut_line(self, index: int) -> None:
        """Обрыв всей линии связи (порта) — со всеми рукавами на ней."""
        line = self.station.lines[index]
        self._taint_cut({(line.name, n.addr) for n in line.nozzles})
        self.cuts |= {(line.name, n.addr) for n in line.nozzles}

    def restore_line(self, index: int) -> None:
        line = self.station.lines[index]
        self.cuts -= {(line.name, n.addr) for n in line.nozzles}

    def restore_all(self) -> None:
        self.cuts.clear()

    def is_cut(self, nz) -> bool:
        return (nz.line.name, nz.addr) in self.cuts

    # ---------- наблюдение ----------

    @staticmethod
    def emu_model(nz):
        """Рукав в имитаторе (у PDE — представление рукава поверх стороны)."""
        return nz.line.emulator.nozzles[nz.addr]

    @staticmethod
    def emu_total_l(nz) -> Decimal:
        """Литровый суммарник рукава в имитаторе (у PDE — по рукаву стороны)."""
        emu = nz.line.emulator
        if isinstance(emu, PdeLineEmulator):
            return emu.emu.nozzles[nz.addr // 10].totals[nz.addr % 10]
        return emu.nozzles[nz.addr].total_l

    def snapshot(self) -> dict:
        """Снимок состояния для отчёта: рукава, посты, заказы, журнал, суммарники, окна."""
        st, ws = self.station, self.ws
        nozzles = []
        for nz in st.nozzles:
            m = self.emu_model(nz)
            o = nz.order
            nozzles.append({
                "pump": nz.pump, "number": nz.number, "addr": nz.addr, "line": nz.line.name, "fuel": nz.fuel,
                "price": str(nz.price), "state": nz.status.state.value, "volume": str(nz.status.volume),
                "awaiting": nz.awaiting, "cut": self.is_cut(nz),
                "emu_up": bool(m.nozzle_up), "emu_state": str(m.state), "emu_total_l": str(self.emu_total_l(nz)),
                "emu_dispensed": str(m.dispensed),
                "order": None if o is None else {
                    "kind": o.kind.value, "value": str(o.value), "price": str(o.price),
                    "prepaid": None if o.prepaid is None else str(o.prepaid), "payment": o.payment,
                    "held": o.held, "accepted": None if o.accepted is None else str(o.accepted),
                    "reset_volume": None if o.reset_volume is None else str(o.reset_volume),
                    "unverified": o.unverified,
                    "counter_start": None if o.counter_start is None else str(o.counter_start)},
            })
        posts = []
        if ws is not None:
            for p in st.pumps():
                v = ws.posts.view_of(p)
                posts.append(asdict(v) if is_dataclass(v) else repr(v))
        journal = list(reversed(self.journal.recent(500)))
        return {
            "clock": self.clock.t,
            "nozzles": nozzles, "posts": posts, "journal": journal,
            "blocked": sorted(st.blocked), "disabled": sorted(st.disabled), "needs_check": sorted(st.needs_check),
            "cuts": sorted([ln, a] for ln, a in self.cuts),
            "windows": None if ws is None else {
                "selected": ws.selected, "basis": ws.basis_dialog is not None, "order": ws.order_dialog is not None,
                "emergency": ws.emergency_dialog is not None, "overlay": ws.overlay.isVisible(),
                "more": ws.panel.more_open},
            "messages": [] if ws is None else [m.text for m in ws.board.active(self.clock())],
            "answers": list(self.answers),
        }

    def digest(self) -> str:
        """Итог прогона для сравнения воспроизводимости: журнал (без реальных дат), суммарники, состояния."""
        snap = self.snapshot()
        rows = [{k: v for k, v in r.items() if k not in ("id", "started", "finished")} for r in snap["journal"]]
        nz = [(n["pump"], n["number"], n["state"], n["volume"], n["emu_total_l"], n["order"]) for n in snap["nozzles"]]
        return repr((rows, nz, snap["blocked"], snap["disabled"], snap["needs_check"], snap["clock"]))

    def grab(self, path: str | Path) -> bool:
        try:
            return self.menu.grab().save(str(path))
        except Exception:  # noqa: BLE001 — снимок экрана не должен ронять отчёт
            return False

    # ---------- закрытие ----------

    def close(self) -> None:
        """Убрать окно и станцию, вернуть тему, подмены и перехватчики. Повторный вызов безвреден; зависшая
        операция не ждётся."""
        if self._closed:
            return
        self._closed = True
        try:
            menu = getattr(self, "menu", None)
            ws = menu.workstation if menu is not None else None
            if ws is not None:
                ws.stop_all_shortcut.setEnabled(False)       # ярлык Ctrl+F9 не должен достаться следующим тестам
                ws.timer.stop()
                if self.hung:
                    for pool in (ws._stop_pool, ws._post_stop_pool, ws._pool):
                        pool.shutdown(wait=False, cancel_futures=True)
                else:
                    ws.shutdown()
            if menu is not None:
                menu._closed = True                           # закрываем мимо «Выход невозможен»
                if getattr(menu, "workstation", None) is not None and menu.workstation is not ws:
                    menu.workstation.stop_all_shortcut.setEnabled(False)
                    if not self.hung:
                        menu.workstation.shutdown()
                if getattr(menu, "kassa", None) is not None:
                    menu.kassa.stop()                         # closeEvent меню обойдён — касса останавливается здесь
                if getattr(menu, "gauges", None) is not None:
                    menu.gauges.stop()                        # и службу уровнемеров
                menu.station.stop()
                menu.close()
                menu.deleteLater()
            if ws is not None:
                ws.hide()
                ws.deleteLater()
            if hasattr(self, "journal"):
                self.journal.close()
            self._flush_deleted()
        finally:
            while self._undo:
                try:
                    self._undo.pop()()
                except Exception:  # noqa: BLE001 — вернуть остальное в любом случае
                    traceback.print_exc()
            shutil.rmtree(self.tmp, ignore_errors=True)
