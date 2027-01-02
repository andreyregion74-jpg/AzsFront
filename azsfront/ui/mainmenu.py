"""Главное меню программы: «Управление» (рабочее место оператора), «Настройка» и заглушки будущих модулей."""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from ..appdir import ROOT as APP_ROOT
from ..version import VERSION, full_version
from .. import backup, devstatus, diag, exchlog, updater
from ..clockwatch import ClockWatch
from ..bases import diag_settings, load_bases, ws_settings
from ..controller import Journal, Station, default_config, load_config
from ..cashin.service import CashInService, make_cashin
from ..kassa import probe as kassa_probe
from ..kassa.base import make_kassa
from ..kassa.service import KassaService
from ..levels.calibration import cylinder_points, points_to_config
from ..levels.journal import TankJournal
from ..levels.service import GaugeService, make_gauge_service
from ..messages import Level
from ..singleton import InstanceLock, warn_already_running
from ..shift.service import ShiftService
from ..stationcfg import migrate, runtime
from ..users.journal import UserStore
from ..users.model import UserData
from ..users.rights import ADMIN, DEFAULTS, MANAGER, OPERATOR, deny_text
from ..users.session import Session, allowed
from .logindialog import ask_login
from .settings.common import com_numbers
from .settings.window import SettingsWindow
from . import theme
from .prefs import load_prefs
from .adminpage import AdminPage
from .shiftpage import ShiftPage
from .theme import base_font, build_qss
from . import workstation as ws
from .workstation import Workstation, shift_gate

ROOT = APP_ROOT
CONFIG = ROOT / "config.json"
HEALTHY_AFTER_MS = 15_000            # через столько работы новая версия считается исправной
CONFIG_NOTICE_S = 60                  # красное «конфигурация переведена» висит минуту или до щелчка

# (кнопка, подсказка серой кнопки | None)
MENU_ITEMS = [
    ("Управление", None),
    ("Смена", None),
    ("Администратор", None),
    ("Настройка", None),
    ("Пароль", None),
    ("Выход", None),
]


def make_service(config: dict) -> KassaService | None:
    """Служба кассы по разделу `kassa` конфига; кассы нет — None. Неизвестный драйвер — ValueError."""
    kcfg = config.get("kassa") or {}
    kassa = make_kassa(kcfg)
    if kassa is None:
        return None
    return KassaService(kassa, timeout=float(kcfg.get("timeout", 20)),
                        status_every=float(kcfg.get("status_every", 60)))


DEMO_CASHIER = "Демо Кассир"
DEMO_PASSWORD = "1"
LOGIN_TIP = "Войдите: кнопка «Пароль»"
DEMO_ADMIN = "Демо Администратор"
DEMO_USERS = [(DEMO_CASHIER, OPERATOR), ("Демо Менеджер", MANAGER), (DEMO_ADMIN, ADMIN)]


def demo_session(journal: Journal) -> Session:
    """Демо: три пользователя (если их ещё нет), вход как «Демо Кассир»."""
    store = UserStore(journal)
    have = {u.full_name: u for u in store.active()}
    for name, kind in DEMO_USERS:
        if name not in have:
            have[name] = store.add(None, UserData(name, kind, DEFAULTS[kind]), DEMO_PASSWORD, DEMO_PASSWORD)
    session = Session(store)
    session.login_trusted(have[DEMO_CASHIER].id)
    return session


def demo_kassa(config: dict, folder: Path) -> dict:
    """Демо-режим: касса-эмулятор, юрлицо и кассир (файлы эмулятора — во временной папке демо)."""
    config.setdefault("legal_entities", []).append(
        {"code": 1, "name": "ООО «Демо»", "inn": "7400000000", "tax_system": "ОСН"})
    config["kassa"] = {"driver": "emul", "legal_entity": 1,
                       "emul": {"receipts_file": str(folder / "kassa_emul.txt"),
                                "state_file": str(folder / "kassa_emul.json"),
                                "commands_file": str(folder / "kassa_emul_cmd.txt")}}
    return config


def demo_discounts(config: dict) -> dict:
    """Демо: две скидки (80 коп/л на всё и 1 руб/л от 20 л), обе — к оплате «банковская карта»."""
    config["discounts"] = [
        {"code": 1, "name": "Зелёные 80 к", "enabled": True,
         "steps": [{"fuel": "*", "from": "0", "kind": "rub", "value": "0.80"}]},
        {"code": 2, "name": "От 20 л", "enabled": True,
         "steps": [{"fuel": "*", "from": "20", "kind": "rub", "value": "1.00"}]},
    ]
    config.setdefault("payments", {}).setdefault("банковская карта", {})["discounts"] = [1, 2]
    return config


def demo_tanks(config: dict) -> dict:
    """Демо: резервуарам — высота и градуировка горизонтального цилиндра, остаток считается с этого момента."""
    now = datetime.now().isoformat(timespec="seconds")
    for t in config.get("tanks") or []:
        capacity = Decimal(str(t["capacity"]))
        t["height_mm"] = 2500 if capacity == 20000 else 2000
        t["calibration"] = {"points": points_to_config(cylinder_points(capacity, t["height_mm"])),
                            "file": "", "loaded": now}
        t["since"] = now
    return config


def make_gauges(config: dict, journal: Journal, tank_journal: TankJournal) -> GaugeService:
    """Служба уровнемеров по конфигу; технологические основания — из `payments`."""
    tech = {b.name for b in load_bases(config) if b.tech}
    return make_gauge_service(config, journal, tank_journal, tech)


CASHIN_BUSY = "Купюроприёмник — идёт приём наличных"

NO_CONTROL_TEXT = "Управление невозможно — откройте смену (главное меню → «Смена» → «Открыть смену»)."

class PageStack(QStackedWidget):
    """Страницы окна (меню, «Управление», «Смена»…): размеры — только открытой страницы. Обычный QStackedWidget
    берёт самую большую из всех, и меню после «Управления» не возвращалось к своему размеру."""

    def __init__(self) -> None:
        super().__init__()
        self.currentChanged.connect(lambda _i: self.updateGeometry())

    def sizeHint(self):  # noqa: N802
        w = self.currentWidget()
        return w.sizeHint() if w is not None else super().sizeHint()

    def minimumSizeHint(self):  # noqa: N802
        w = self.currentWidget()
        return w.minimumSizeHint() if w is not None else super().minimumSizeHint()


class MainMenu(QWidget):
    cashin_event = Signal(str, object)          # из потока службы купюроприёмника — в поток окна

    def __init__(self, station: Station, config: dict, journal: Journal, config_path: Path = CONFIG,
                 warnings: list[str] | None = None, demo: bool = False, session: Session | None = None):
        """`config` — сырой конфиг (новый формат); станции и рабочему месту уходит его сборка `runtime`.
        `warnings` — предупреждения перевода старого файла: показываются на доске рабочего места.
        `demo` — смена открывается сама (старший — кассир настроек или демо, счётчики с имитаторов)."""
        super().__init__()
        self.setWindowTitle(config.get("station", "АЗС"))
        self.station, self.config, self.journal, self.config_path = station, config, journal, Path(config_path)
        self.warnings = list(warnings or [])
        self.session = session
        self._closing = False
        self.workstation: Workstation | None = None
        self.shift_page: ShiftPage | None = None
        self.admin_page: AdminPage | None = None
        self._closed = False
        self._menu_geometry = None              # окно меню до перехода на страницу (QRect)
        self._notices: list[tuple[str, str]] = []   # зелёные сообщения до появления рабочего места
        self._pending: dict | None = None       # сохранённые настройки ждут конца операций
        self._saved: dict | None = None         # записаны в файл, но не применены (ошибка) — их видит окно настроек
        try:                                    # касса живёт вместе со станцией: создаётся и останавливается здесь
            self.kassa = make_service(config)
        except ValueError as e:
            self.kassa = None
            self.warnings.append(str(e))
        self.data_dir = Path(config_path).parent            # папки logs и backup — рядом с config.json
        self.apply_diagnostics(config)
        if not demo and diag_settings(config)["backup"]:
            self.backup_now("запуск программы")
        if self.kassa is not None:
            self.kassa.start()
        self.tank_journal = TankJournal(journal)    # одна на журнал; блокировки и замеры — в базе
        self.station.set_blocked_tanks(self.tank_journal.blocked())
        self.gauges = make_gauges(config, journal, self.tank_journal)       # живёт вместе со станцией, как касса
        self.gauges.start()
        self.cashin_event.connect(self._on_cashin)
        try:
            self.cashin = self._make_cashin(config)
        except (ValueError, TypeError) as e:
            self.cashin = None
            self.warnings.append(f"Купюроприёмник: {e}")
        if self.cashin is not None:
            self.cashin.start()
        self.shift = ShiftService(journal)          # одна на журнал; состояние смены — в базе
        self.station.sales_open = shift_gate(self.shift)
        self._start_clockwatch()
        if demo:                                    # опрос ещё не запущен (main стартует станцию после меню):
            self.station.poll_once()                # один круг — пистолеты на связи, счётчики читаются
            wsc = ws_settings(config)
            if session is not None:
                self.shift.ensure_open_demo(self.station, session.full_name or DEMO_CASHIER, session.inn)
            else:
                self.shift.ensure_open_demo(self.station, str(wsc.get("cashier") or DEMO_CASHIER),
                                            str(wsc.get("cashier_inn") or ""))

        self.stack = PageStack()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)

        self.setFont(base_font())                # окна поверх меню (настройки, сообщения) наследуют тему от корня
        self.setStyleSheet(build_qss())
        self.menu_page = QWidget()
        self.menu_page.setObjectName("mainmenu")
        self.menu_page.setFont(base_font())
        self.menu_page.setStyleSheet(build_qss())
        page = QVBoxLayout(self.menu_page)
        page.addStretch(1)
        # карточка, как окно «Регистрация пользователя»: полоса с названием АЗС, голубая панель с кнопками,
        # внизу — вошедший и версия
        self.card = QFrame()
        self.card.setObjectName("menuCard")
        card = QVBoxLayout(self.card)
        card.setContentsMargins(0, 0, 0, 0)
        card.setSpacing(0)
        self.title = title = QLabel(config.get("station", "АЗС"))
        title.setObjectName("menuTitle")
        title.setAlignment(Qt.AlignCenter)
        card.addWidget(title)
        self.menu_panel = QFrame()
        self.menu_panel.setObjectName("menuPanel")
        col = QVBoxLayout(self.menu_panel)
        card.addWidget(self.menu_panel)
        self.menu_foot = QFrame()
        self.menu_foot.setObjectName("menuFoot")
        foot = QHBoxLayout(self.menu_foot)
        foot.setSpacing(theme.px(24))
        self.user_label = QLabel("")
        self.user_label.setVisible(session is not None)
        foot.addWidget(self.user_label, 1)
        self.version_label = QLabel(f"Версия {full_version()}")      # какая версия стоит на этой АЗС
        foot.addWidget(self.version_label)
        card.addWidget(self.menu_foot)
        page.addWidget(self.card, 0, Qt.AlignHCenter)
        self.buttons: dict[str, QPushButton] = {}
        for text, tip in MENU_ITEMS:
            b = QPushButton(text.upper())                   # ключ — обычное название, на кнопке — как «ПРИНЯТЬ»
            if tip:
                b.setEnabled(False)
                b.setToolTip(tip)
            if text == "Администратор":                 # доступна без сессии; с сессией — по правам (update_access)
                b.setEnabled(True)
                b.setToolTip("")
            self.buttons[text] = b
            col.addWidget(b, 0, Qt.AlignHCenter)
        page.addStretch(2)
        self._menu_look()
        self.stack.addWidget(self.menu_page)

        self.buttons["Управление"].clicked.connect(self.open_workstation)
        self.buttons["Смена"].clicked.connect(self.open_shift_page)
        self.buttons["Администратор"].clicked.connect(self.open_admin_page)
        self.buttons["Настройка"].clicked.connect(self.open_settings)
        self.buttons["Пароль"].clicked.connect(self.login)
        self.buttons["Выход"].clicked.connect(self.close)
        self.update_access()

    ask_login = staticmethod(ask_login)
    # смена закрыта — «Управление» не открывается (тесты подменяют, чтобы не показывать окно)
    no_control = staticmethod(lambda parent: QMessageBox.information(parent, "Управление", NO_CONTROL_TEXT))

    # ---------- диагностика и резервные копии ----------

    # ---------- защита от перевода системного времени (мягкий режим) ----------

    def _start_clockwatch(self) -> None:
        """Слежение за часами: при запуске — сравнение с последней отметкой в базе, потом раз в секунду.
        Обнаружение — запись в базе (попадёт в сменный отчёт), в журнал пользователей и красное сообщение в «Управлении»."""
        def shift_id() -> int | None:
            cur = self.shift.current()
            return cur.id if cur is not None else None

        self.clockwatch = ClockWatch(self.journal, user=lambda: self.session.full_name if self.session else "",
                                     shift_id=shift_id)
        self.clockwatch.on_event = self._clock_event
        self.shift.opened_hooks.append(lambda shift: self.clockwatch.attach_pending(shift.id))
        self.clockwatch.start()
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self.clockwatch.check)
        self._clock_timer.start(1000)
        if updater.is_installed(APP_ROOT):          # свежая версия проработала 15 с — откатываться с неё не нужно
            QTimer.singleShot(HEALTHY_AFTER_MS, lambda: updater.mark_healthy(APP_ROOT, VERSION))

    def restart_after_update(self) -> None:
        """Выйти кодом «запустите меня снова»: запускатель стартует новую версию (после установки обновления)."""
        QApplication.instance().setProperty("azsfront_restart", True)
        self.close()

    def _clock_event(self, event) -> None:
        exchlog.log("ПРОГРАММА", f"системное время: {event.message}")
        if self.session is not None:
            self.session.store.log(self.session.user, "Изменение системного времени", event.message)

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / backup.BACKUP_DIR

    def apply_diagnostics(self, config: dict) -> None:
        """Подробный журнал обмена — по настройке «Управление → Диагностика» (применяется сразу)."""
        on = diag_settings(config)["exchange_log"]
        exchlog.configure(self.log_dir if on else None)
        exchlog.log("ПРОГРАММА", f"журнал включён; АЗС «{config.get('station', '')}»; версия {full_version()}")

    def backup_now(self, reason: str) -> Path | None:
        """Копия журнала и config.json в папку `backup`; None — не вышло (ошибка пишется в журнал обмена)."""
        try:
            with self.journal.lock:
                dest = backup.make_backup(None if self.journal.path == ":memory:" else self.journal.db,
                                          self.config_path, self.backup_dir,
                                          diag_settings(self.config)["backup_keep"], reason)
        except Exception as e:  # noqa: BLE001
            exchlog.log("ПРОГРАММА", f"резервная копия не сделана ({reason}): {e}")
            return None
        exchlog.log("ПРОГРАММА", f"резервная копия ({reason}): {dest}")
        self.notify("backup", f"Резервная копия сохранена ({reason})")
        return dest

    def notify(self, key: str, text: str) -> None:
        """Зелёное сообщение оператору: сразу на доску рабочего места, а без него — когда оно откроется."""
        ws = self.workstation
        if ws is not None:
            ws.board.post(key, Level.GREEN, text, None, now=ws.clock())
        else:
            self._notices.append((key, text))

    def collect_log(self, out: Path) -> Path:
        """zip для отправки: журналы обмена, config.json без паролей, сведения о программе."""
        return diag.collect(self.config, self.log_dir, out)

    def update_access(self) -> None:
        """Кнопки по правам вошедшего (без сессии — всё, как раньше); «Управление» гаснет и на время закрытия смены."""
        s = self.session
        if s is None:
            self.buttons["Управление"].setEnabled(not self._closing)
            return
        user = s.user
        self.user_label.setText(f"Пользователь: {user.full_name}" if user else LOGIN_TIP)

        def setb(name: str, ok: bool, tip: str) -> None:
            b = self.buttons[name]
            b.setEnabled(ok)
            b.setToolTip("" if ok else tip)

        entered = user is not None
        setb("Управление", entered and not self._closing, "Идёт закрытие смены" if entered else LOGIN_TIP)
        setb("Смена", entered, LOGIN_TIP)
        setb("Администратор", s.can("users") or s.can("user_log") or s.can("update"),
             deny_text("users") if entered else LOGIN_TIP)
        setb("Настройка", s.can("settings"), deny_text("settings") if entered else LOGIN_TIP)

    def login(self) -> None:
        """Кнопка «Пароль»: окно входа, затем кнопки по правам нового пользователя."""
        if self.session is None:
            return
        type(self).ask_login(self, self.session)
        self.update_access()

    def relook(self) -> None:
        """Тема и размер шрифта могли смениться в «Управлении» — меню подхватывает их при возврате."""
        self.setFont(base_font())
        self.setStyleSheet(build_qss())
        self.menu_page.setFont(base_font())
        self.menu_page.setStyleSheet(build_qss())
        self._menu_look()

    def _menu_look(self) -> None:
        """Цвета и размеры карточки меню по текущей теме (при запуске и после смены темы в «Управлении»)."""
        t = theme.tok
        self.card.setStyleSheet(
            f"QFrame#menuCard{{border:1px solid {t('border_soft')};border-radius:4px;background:{t('bg')};}}"
            f"QLabel#menuTitle{{background:{t('bar')};color:{t('bar_text')};padding:{theme.px(10)}px;"
            f"border-top-left-radius:4px;border-top-right-radius:4px;}}"
            f"QFrame#menuPanel{{background:{t('bar')};border:none;}}"
            f"QFrame#menuFoot{{background:{t('bg')};border:none;border-top:1px solid {t('border_soft')};}}"
            f"QFrame#menuFoot QLabel{{color:{t('text_muted')};background:transparent;}}")
        m = theme.px(24)
        self.menu_panel.layout().setContentsMargins(m, theme.px(16), m, theme.px(20))
        self.menu_panel.layout().setSpacing(theme.px(10))
        tf = base_font()
        tf.setPixelSize(theme.px(24))
        tf.setBold(True)
        self.title.setFont(tf)
        bold = theme.button_font(16)
        bold.setBold(True)
        for b in self.buttons.values():
            b.setFixedWidth(theme.px(320))
            b.setFont(bold)
            b.setMinimumHeight(0)                       # высота по стилю — иначе после смены темы меню другого размера
            b.setMinimumHeight(max(theme.min_button(), theme.px(48), b.sizeHint().height()))

    def open_workstation(self) -> None:
        if self.shift is not None and self.shift.current() is None:     # без открытой смены отпуска нет
            type(self).no_control(self)
            return
        self._show_workstation()

    def _show_workstation(self) -> None:
        """Показать «Управление» без проверки смены (смена закрылась, пока окно было открыто; тесты)."""
        self._leave_menu()
        if self._pending is not None and not self._apply_blockers():
            self.apply_config(self._pending)            # операции закончились — отложенные настройки
        if self.workstation is None:
            self.workstation = Workstation(self.station, runtime(self.config), self.journal, kassa=self.kassa,
                                           shift=self.shift, gauges=self.gauges, tank_journal=self.tank_journal,
                                           session=self.session, clockwatch=self.clockwatch)
            ws = self.workstation
            for key, text in self._notices:                 # «Настройки применены», «Резервная копия сохранена»
                ws.board.post(key, Level.GREEN, text, None, now=ws.clock())
            self._notices = []
            self.cashin_messages()
            if self.warnings:                               # не модальное окно: серое сообщение на доске, один раз
                ws.board.post("config", Level.GREY, "Конфигурация переведена в новый формат: "
                              + "; ".join(self.warnings), None, now=ws.clock())
                ws.status.history_requested.connect(lambda: ws.board.clear("config"))      # щелчок — прочитано
                QTimer.singleShot(round(CONFIG_NOTICE_S * 1000), lambda: ws.board.clear("config"))
            self.workstation.exit_requested.connect(self.back_to_menu)
            self.stack.addWidget(self.workstation)
        self.stack.setCurrentWidget(self.workstation)
        self.workstation.setFocus()
        self._show_page_window()

    def open_shift_page(self) -> None:
        """Окно «Смена»: открытие и закрытие смены, сверка счётчиков, сменный отчёт."""
        self._leave_menu()
        if self.shift_page is None:
            self.shift_page = ShiftPage(self)
            self.shift_page.back.connect(self.back_to_menu)
            self.stack.addWidget(self.shift_page)
        self.shift_page.show_main()
        self.stack.setCurrentWidget(self.shift_page)
        self.shift_page.setFocus()
        self._show_page_window()

    def open_admin_page(self) -> None:
        """Окно «Администратор»: пользователи и журнал пользователей (нужна сессия)."""
        if self.session is None:
            return
        self._leave_menu()
        if self.admin_page is None:
            self.admin_page = AdminPage(self)
            self.admin_page.back.connect(self.back_to_menu)    # back_to_menu обновит кнопки: права могли измениться
            self.stack.addWidget(self.admin_page)
        self.admin_page.show_main()
        self.stack.setCurrentWidget(self.admin_page)
        self.admin_page.setFocus()
        self._show_page_window()

    def set_closing(self, closing: bool) -> None:
        """Пока идут шаги закрытия смены, «Управление» недоступно."""
        self._closing = closing
        self.update_access()

    def _leave_menu(self) -> None:
        """Запомнить, где и какого размера было окно меню: после страниц оно вернётся таким же."""
        if self.stack.currentWidget() is self.menu_page and not (self.isMaximized() or self.isFullScreen()):
            self._menu_geometry = self.geometry()

    def _show_page_window(self) -> None:
        """Развёрнуто, с заголовком: панель задач Windows видна, рядом можно работать в других программах."""
        if not self.isMaximized():
            self.showMaximized()

    def back_to_menu(self) -> None:
        self.relook()
        self.update_access()
        self.stack.setCurrentWidget(self.menu_page)
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
        if self._menu_geometry is not None:            # Windows, пока окно развёрнуто, запоминает размер побольше
            self.setGeometry(self._menu_geometry)

    # --- купюроприёмник ---

    def _make_cashin(self, config: dict) -> CashInService | None:
        svc = make_cashin(config, self.journal)
        if svc is not None:
            svc.on_event = self.cashin_event.emit
        return svc

    def _on_cashin(self, kind: str, _data) -> None:
        if kind in ("status", "disputed", "credited", "offline", "fault"):
            self.cashin_messages()

    def cashin_messages(self) -> None:
        """Сообщения купюроприёмника на доске «Управления»; снимаются, когда причина ушла."""
        ws = self.workstation
        if ws is None:
            return
        svc, found = self.cashin, {}
        if svc is not None:
            st = svc.status()
            for b in svc.journal.disputed():
                what = f"{b['amount']} ₽" if b["amount"] else "неизвестного номинала"
                found[f"cashin:bill:{b['id']}"] = (Level.RED, f"Купюроприёмник: спорная купюра {what}, проверьте кассету "
                                                   "(Параметры системы → Устройства → Купюроприёмник → Проверка)")
            if svc.last_error is not None:
                found["cashin:state"] = (Level.YELLOW, f"Купюроприёмник {st.text}")
            elif st.online and not st.ready and st.text != "готовится":
                found["cashin:state"] = (Level.YELLOW, f"Купюроприёмник: {st.text}")
            elif st.cassette >= svc.warn:
                found["cashin:cassette"] = (Level.YELLOW, f"Купюроприёмник: в кассете {st.cassette} купюр из "
                                            f"{svc.capacity} — пора вынимать")
        for m in list(ws.board.active(ws.clock())):
            if m.key.startswith("cashin:") and m.key not in found:
                ws.board.clear(m.key)
        for key, (level, text) in found.items():
            ws.board.post(key, level, text, None, now=ws.clock())

    def cashin_check(self) -> str:
        """«Проверка купюроприёмника» из настроек; текст — почему нельзя."""
        if self.cashin is None:
            return "Сначала сохраните настройки — проверяется работающий купюроприёмник."
        from .cashincheck import CashinCheck
        who = self.session.full_name if self.session is not None else ""
        CashinCheck(self.cashin, who, QApplication.activeWindow() or self).exec()
        self.cashin_messages()
        return ""

    def _active_ops(self) -> list[str]:
        return (self.workstation.active_operations() if self.workstation is not None    # там же магазин и приём
                else ws.active_operations(self.station))

    def _apply_blockers(self) -> list[str]:
        """Что не даёт пересобрать станцию сейчас: операции и напоминание «аварийный сброс — верните клиенту»
        (оно живёт в «Управлении» и пропало бы вместе с ним)."""
        ops = self._active_ops()
        if self.cashin is not None and self.cashin.busy:
            ops.append(CASHIN_BUSY)
        if self.shift_page is not None and self.shift_page.operation:
            ops.append(self.shift_page.operation)      # открытие / закрытие смены: станция и касса нужны шагам
        if self.workstation is not None:
            ops += [f"ТРК {p} — аварийный сброс: верните клиенту" for p in sorted(self.workstation.emergency_posts())]
        ops += [f"ТРК {p} — не оплачена постоплата" for p in self.station.pumps() if self.journal.unpaid(p)]
        return ops

    def open_settings(self, page: str | None = None) -> None:
        """«Параметры системы»; `page` — сразу на нужной странице («devices» — из кнопки «Устройства» окна «Смена»)."""
        if not allowed(self.session, "settings", "Главное меню"):
            return
        dlg = SettingsWindow(self, self._pending or self._saved or self.config, self.config_path,
                             warnings=self.warnings, shift_open=self.shift.is_open,
                             applied_fuels={f.get("name") for f in self.config.get("fuels") or []},
                             on_saved=self._saved_in_window, device_status=self.device_status,
                             kassa_probe=(self.kassa_check, self.kassa_search),
                             cashin_check=self.cashin_check)
        if page:
            dlg.open_page(page)
        if dlg.exec() and not getattr(dlg, "saved_live", False):
            self._saved_in_window(dlg.cfg)

    def device_status(self) -> dict:
        """Связь работающих линий ТРК, уровнемеров и кассы — для «Параметры системы → Устройства»."""
        return devstatus.statuses(self.station, self.gauges, self.kassa, self.cashin)

    def kassa_check(self, kassa_cfg: dict):
        """«Проверка связи» кассы из настроек (поток страницы): те же настройки — через работающую службу."""
        return kassa_probe.check(kassa_cfg, self.kassa, self.config.get("kassa"))

    def kassa_search(self, kassa_cfg: dict, progress=None):
        """«Поиск оборудования»: свободные порты системы; порты линий ТРК и работающей кассы не трогаются."""
        busy: dict[int, str] = {}
        for line in self.config.get("lines") or []:
            port = str(line.get("port", "")).upper()
            if port.startswith("COM") and port[3:].isdigit():
                busy[int(port[3:])] = f"линия {line.get('name', '')}".strip()
        running = (self.config.get("kassa") or {}).get("poscenter") or {}
        if self.kassa is not None and running.get("connection", "com") == "com" and str(running.get("com_port", "")).isdigit():
            busy[int(running["com_port"])] = "работающая касса"
        return kassa_probe.search(kassa_cfg, com_numbers(), busy, progress)

    def _saved_in_window(self, cfg: dict) -> None:
        """«Сохранить» в «Параметрах системы»: окно остаётся открытым, настройки применяются сразу."""
        self.warnings = []                                  # файл переписан в новом формате
        self.settings_saved(cfg)

    def settings_saved(self, cfg: dict) -> None:
        """Настройки записаны в config.json: применить сейчас или, если идут операции, — когда закончатся."""
        ops = self._apply_blockers()
        if ops:
            self._pending = cfg
            QMessageBox.information(self, "Настройки", "Настройки сохранены. Применить сейчас нельзя — идут "
                                    "операции:\n\n" + "\n".join(f"• {o}" for o in ops) + "\n\nНастройки "
                                    "применятся, когда операции закончатся (при входе в «Управление»).")
            return
        self.apply_config(cfg)

    def apply_config(self, config: dict) -> bool:
        """Применить настройки без перезапуска программы: выключить устройства (опрос, порты),
        собрать станцию по новым настройкам, включить. Журнал, смена, посты «требует проверки» — в базе."""
        try:
            new = Station(runtime(config), self.journal)    # порты ещё не открываются — ошибка настроек не роняет работу
            new_kassa = make_service(config)                # касса тоже: порт откроет start()
            new_gauges = make_gauges(config, self.journal, self.tank_journal)    # и уровнемеры
            new.set_blocked_tanks(self.tank_journal.blocked())
            new_cashin = self._make_cashin(config)          # и купюроприёмник
        except Exception as e:  # noqa: BLE001
            self._saved, self._pending = config, None   # в файле — они: окно настроек откроется с ними
            QMessageBox.warning(self, "Настройки", f"Настройки сохранены, но не применены — ошибка в них:\n{e}\n\n"
                                "Работа продолжается со старыми настройками.")
            return False
        if self.workstation is not None:
            self.workstation.shutdown()                 # сначала исполнитель операций,
            self.stack.removeWidget(self.workstation)
            self.workstation.deleteLater()
            self.workstation = None
        if self.kassa is not None and not self.kassa.stop():    # касса освобождает порт
            QMessageBox.warning(self, "Касса", "Касса не ответила и не освободилась — новая касса может не "
                                "открыть порт. Проверьте кассу.")
        if not self.gauges.stop():
            QMessageBox.warning(self, "Уровнемеры", "Опрос уровнемеров не остановился — проверьте уровнемеры.")
        if self.cashin is not None and not self.cashin.stop():
            QMessageBox.warning(self, "Купюроприёмник", "Опрос купюроприёмника не остановился — порт может быть занят.")
        self.station.stop()                             # потом опрос и линии (порты освобождаются)
        self.gauges = new_gauges
        new_gauges.start()
        self.kassa = new_kassa
        if new_kassa is not None:
            new_kassa.start()
        self.cashin = new_cashin
        if new_cashin is not None:
            new_cashin.start()
        new.sales_open = shift_gate(self.shift)         # до start(): первый же заказ уже видит смену
        new.take_flags(self.station)                    # «Стоп», «СТОП ВСЕ», отключения оператора остаются
        self.station, self.config, self._pending, self._saved = new, config, None, None
        self.apply_diagnostics(config)
        new.start()                                     # занятый порт переоткрывается каждым кругом опроса
        name = config.get("station", "АЗС")
        self.setWindowTitle(name)
        self.title.setText(name)
        self.notify("settings", "Настройки сохранены и применены")
        return True

    def closeEvent(self, e) -> None:  # noqa: N802
        page = self.shift_page
        if not self._closed and page is not None and page.operation:
            # открытие / закрытие смены (чтение счётчиков, Z) — выход запрещён, окно «Смена» остаётся
            self.stack.setCurrentWidget(page)
            text = f"Выход невозможен: {page.operation}"
            if text not in page.busy_label.text():
                page.busy_label.setText(f"{page.busy_label.text()}\n{text}".strip())
            e.ignore()
            return
        if not self._closed and e.spontaneous() and self.stack.currentWidget() is not self.menu_page:
            # крестик заголовка на «Управлении», «Смене», «Администраторе» — как «Выход»: назад в главное меню,
            # программа (опрос колонок, касса, уровнемеры) работает дальше
            e.ignore()
            if self.stack.currentWidget() is self.workstation:
                self.workstation.request_exit()             # те же проверки, что у кнопки «Выход»
            else:
                self.back_to_menu()
            return
        if not self._closed and self.cashin is not None and self.cashin.busy:
            QMessageBox.warning(self, "Выход", f"Выход невозможен: {CASHIN_BUSY}")
            e.ignore()
            return
        ops = self._active_ops()
        if not self._closed and ops:
            # активные операции — выход запрещён: «Управление» с красным «Выход невозможен: …»
            # показать «Выход невозможен» надо и при закрытой смене — без проверки смены
            if self.workstation is None:
                self._show_workstation()
            if not self.workstation.confirm_exit():
                self._show_workstation()
                e.ignore()
                return
        if not self._closed:                                # Workstation встроен — его closeEvent не придёт
            self._closed = True
            exchlog.log("ПРОГРАММА", "выход из программы")
            self._clock_timer.stop()
            self.clockwatch.stop()
            try:
                if self.workstation is not None:
                    self.workstation.shutdown()             # сначала исполнитель операций,
            finally:
                try:
                    if self.kassa is not None:
                        self.kassa.stop()                   # касса (порт свободен),
                finally:
                    try:
                        self.gauges.stop()                  # уровнемеры,
                    finally:
                        try:
                            if self.cashin is not None:
                                self.cashin.stop()          # купюроприёмник,
                        finally:
                            self.station.stop()             # потом опрос и линии
                            exchlog.configure(None)
        super().closeEvent(e)


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv if argv is None else argv)
    demo = "--demo" in argv
    if demo:        # имитаторы, журнал и настройки во временной папке — config.json не трогается
        tmp = Path(tempfile.mkdtemp(prefix="azsfront-demo-"))
        config, journal_path, config_path = default_config(), tmp / "journal.sqlite3", tmp / "config.json"
        demo_kassa(config, tmp)
        demo_discounts(config)
        demo_tanks(config)
    else:
        config_path, journal_path = CONFIG, ROOT / "data" / "journal.sqlite3"
        if not config_path.exists():
            import json
            config_path.write_text(json.dumps(default_config(), ensure_ascii=False, indent=2), encoding="utf-8")
        config = load_config(config_path)
        config.setdefault("diagnostics", {"exchange_log": True, "backup": True, "backup_keep": 10})   # тестовая сборка
    lock = InstanceLock(ROOT)
    if not demo and not lock.acquire():         # вторая копия с той же базой и портами — не запускаем (код 0: не «сбой»)
        warn_already_running()
        sys.exit(0)
    config, warnings = migrate(config)          # в память; файл меняется только по «Сохранить»
    if demo:
        warnings = []                           # настройки демо готовые — оператору проверять нечего
    app = QApplication(argv)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("azsfront.ico"))))     # значок окон и панели задач
    prefs = load_prefs()
    theme.apply_theme(app, prefs["theme"], prefs["large"])      # тема и размер шрифта — как оператор оставил
    journal = Journal(journal_path)
    station = Station(runtime(config), journal)
    session = demo_session(journal) if demo else Session(UserStore(journal))
    menu = MainMenu(station, config, journal, config_path, warnings, demo=demo, session=session)
    station.start()                             # после меню: демо-смена читает счётчики первым кругом опроса
    menu.show()
    if not demo:
        QTimer.singleShot(0, menu.login)
    code = app.exec()
    sys.exit(updater.RESTART_CODE if app.property("azsfront_restart") else code)
