"""Главный экран оператора: посты, корзина, панель поста, строка сообщений. Тонкий слой над моделями без Qt."""

from __future__ import annotations

import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from typing import Callable

from PySide6.QtCore import QSize, QTimer, Qt, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import (QAbstractScrollArea, QDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QListWidget,
                               QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

import subprocess
from functools import partial

from ..bases import cashless_names, default_basis, load_bases, operator_bases, tech_basis, ws_settings
from ..controller import EMERGENCY_CHECK, Journal, Station
from ..discounts.model import basis_discounts
from ..kassa.emul import EMUL_INDICATOR, EMUL_WARNING, is_emulator
from ..kassa.fuel import FuelReceipts
from ..kassa.journal import CHOICE, ERROR, PENDING, ReceiptJournal
from ..kassa.service import KassaService
from ..levels.journal import TankJournal
from ..levels.service import GaugeService
from ..levels.views import views_from_readings
from ..messages import TEXT_Z, Level, MessageBoard, check_station
from ..protocols.common import ProtocolError, Rejected, State
from ..reports.html_out import to_html
from ..reports.shift_report import shift_doc, shift_report
from ..shift.service import ShiftService
from ..tanks import has_stock, load_tanks, tank_views
from ..users.rights import deny_text
from ..users.session import Session, allowed
from .basket import Basket, OrderLine
from .postpanel import PostPanel
from . import sound
from .basisdialog import BasisDialog
from .emergencydialog import EmergencyDialog
from .movedialog import MoveDialog
from .settledialog import SettleDialog
from .postmodel import fmt_money, post_view, tank_block_text
from .orderdialog import OrderDialog
from .orderlogic import Unit, reorder_from
from .overlay import Overlay
from .kassapage import KassaPage
from .pages import ActPage, BloknotPage, HelpPage
from .salespage import SalesPage
from .shiftpage import KASSA_NOTE, ReportView, edit_cash
from .tankspage import TanksDetailPage, open_receipts, tank_block_menu
from .posts import PostList
from .tankstrip import ERROR_TEXT, TankStrip
from .statusbar import StatusLine
from . import theme
from .prefs import PREFS_PATH, save_prefs
from .theme import base_font, build_qss, px

TICK_MS = 500
TANKS_EVERY = 5.0                # полоса резервуаров обновляется не чаще раза в 5 с и после налива
STOP_ALL_KEY = QKeySequence(Qt.CTRL | Qt.Key_F9)
SHIFT_CLOSED_TEXT = "Смена закрыта — откройте смену (главное меню → Смена)"
ORDER_REFUSED_TEXT = "Смена закрыта — заказ не принимается"


def shift_gate(shift: ShiftService):
    """`Station.sales_open` по службе смены. Не бросает: ошибка чтения базы — смена считается закрытой."""
    def gate() -> bool:
        try:
            return bool(shift.is_open)
        except Exception:  # noqa: BLE001
            return False
    return gate
NO_SHIFTS_TEXT = "Смен ещё не было"
EMERGENCY_SECONDS = 60           # «аварийный сброс — верните клиенту» висит минуту или до нового заказа на посту


Z_SOON_HOURS = 23                # смена кассы старше — напоминание снять Z-отчёт


def active_operations(station: Station, receipts: FuelReceipts | None = None) -> list[str]:
    """Незавершённые операции, при которых выход из «Управления» и из программы запрещён — единый источник для
    рабочего места и главного меню. Сейчас — посты: «ТРК 1 — заказ» (удержанный, отправленный, недолив, «Сброс»
    с налитым) или «ТРК 3 — налив» (идёт налив или остановленный налив без заказа) и чеки «ТРК 2 — чек» (ждёт
    выбора ЧЕК / БЕЗ ЧЕКА или печатается). Сюда же добавятся незакрытая корзина магазина и незавершённый приём
    топлива."""
    out = []
    if receipts is not None:
        for r in receipts.unprinted():
            if r["state"] in (CHOICE, PENDING):
                out.append(f"ТРК {r['pump']} — чек" if r["pump"] is not None else "чек")
    for pump in station.pumps():
        nzs = [n for n in station.nozzles if n.pump == pump]
        if any(n.status.state == State.FUELING or (n.order is None and n.status.state == State.STOPPED)
               for n in nzs):
            out.append(f"ТРК {pump} — налив")
        elif any(n.order is not None for n in nzs):     # «ожидание» без заказа — устаревшее, не операция
            out.append(f"ТРК {pump} — заказ")
    return out


def ask_cancel(parent: QWidget, nz) -> bool:
    """«Отменить заказ» во время налива — переспрос. Подменяется в тестах (Workstation.ask_cancel)."""
    box = QMessageBox(QMessageBox.Question, "Отменить заказ",
                      f"{nz.title}: идёт налив.\nОстановить налив и отменить заказ?\n"
                      "Налитое будет записано в журнал.", QMessageBox.Yes | QMessageBox.No, parent)
    box.button(QMessageBox.Yes).setText("Да")
    box.button(QMessageBox.No).setText("Нет")
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


def ask_yes(parent: QWidget, text: str) -> bool:
    return QMessageBox.question(parent, "Касса", text, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes


def ask_amount(parent: QWidget, text: str) -> Decimal | None:
    value, ok = QInputDialog.getDouble(parent, "Касса", text, 0.0, 0.01, 10_000_000.0, 2)
    return Decimal(str(value)).quantize(Decimal("0.01")) if ok else None


def ask_unverified(parent: QWidget, nz) -> bool:
    """Заказ «не подтверждён» суммарником — снять ли его. Подменяется в тестах (Workstation.ask_unverified)."""
    box = QMessageBox(QMessageBox.Warning, "Отменить заказ",
                      f"{nz.title}: налив не подтверждён суммарником.\nСнять заказ? Проверьте колонку.\n"
                      "В журнал будет записана строка 0 л «не подтверждено».", QMessageBox.Yes | QMessageBox.No,
                      parent)
    box.button(QMessageBox.Yes).setText("Да")
    box.button(QMessageBox.No).setText("Нет")
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


class ElidedLabel(QLabel):
    """Подпись в одну строку: не требует ширины (никогда не раздвигает окно), длинный текст обрезается «…»,
    полный текст — в `text()` и подсказке."""

    def __init__(self):
        super().__init__("")
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def text(self) -> str:
        return self._full

    def displayed_text(self) -> str:
        return QLabel.text(self)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text
        self.setToolTip(text)
        self._elide()

    def _elide(self) -> None:
        m = self.contentsMargins()
        room = max(0, self.width() - m.left() - m.right())
        super().setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, room) if self.width() > 1 else self._full)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._elide()

    def minimumSizeHint(self):  # noqa: N802
        h = super().minimumSizeHint().height()
        return QSize(0, h)


ONCE_SECONDS = 10        # жёлтое «один раз при входе» гаснет само, дальше — в истории


def _alarm_level(alarm) -> Level:
    """Мёртвый остаток резервуара — серое, нет связи с уровнемером — жёлтое, вода и перелив — красные."""
    return {"empty": Level.GREY, "offline": Level.YELLOW}.get(alarm.kind, Level.RED)


class Workstation(QWidget):
    events = Signal(str, object)         # мост: события Station.on_event из потока опроса -> поток окна
    kassa_events = Signal(str, object)   # мост: события службы кассы и чеков из её потока -> поток окна
    gauge_events = Signal(str, object)   # мост: события службы уровнемеров из её потока -> поток окна
    exit_requested = Signal()            # «Выход»: решает хозяин окна (главное меню)
    pick_done = Signal(object)                  # закрытие поста по «Чек» / «Без чека» завершено (пистолет)
    op_done = Signal(object, object, object)    # (pump, ключ сообщения, текст ошибки | None) из рабочего потока
    ask_cancel = staticmethod(ask_cancel)        # (parent, рукав) -> bool: остановить налив и отменить заказ
    ask_unverified = staticmethod(ask_unverified)    # (parent, рукав) -> bool: снять неподтверждённый заказ
    ask_yes = staticmethod(ask_yes)              # (parent, текст) -> bool: подтверждение команды кассы
    ask_amount = staticmethod(ask_amount)        # (parent, текст) -> Decimal | None: сумма внесения / выплаты
    edit_cash = staticmethod(edit_cash)          # (parent, служба смены, конфиг, журнал): «Движение наличных»

    def __init__(self, station: Station, config: dict, journal: Journal,
                 clock: Callable[[], float] = time.monotonic, kassa: KassaService | None = None,
                 shift: ShiftService | None = None, gauges: GaugeService | None = None,
                 tank_journal: TankJournal | None = None, session: Session | None = None, clockwatch=None):
        """`shift` — служба смены: при закрытой смене заказ не принимается, чеки — с кассиром смены.
        None — без проверки смены (кассир из настроек)."""
        super().__init__()
        self.setObjectName("workstation")
        self.setFont(base_font())
        self.setStyleSheet(build_qss())
        self.prefs_path = PREFS_PATH                  # куда set_look() запоминает тему и размер шрифта (None — не писать)
        self.station, self.config, self.journal, self.clock = station, config, journal, clock
        self.clockwatch = clockwatch                    # слежение за часами: перевод времени — красное сообщение
        self._clock_posted: set[int] = set()
        self.bases = load_bases(config)
        self.settings = ws_settings(config)
        self.board = MessageBoard()
        self.selected = 0
        self._dirty = True                   # события только помечают; обновление — на ближайшем tick()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ws-op")   # команды оператора по порядку
        # «Стоп все» — свой поток, вне очереди операций: не ждёт зависшую команду; повторные нажатия, пока
        # предыдущий ещё идёт, игнорируются
        self._stop_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ws-stop")
        self._stopping = threading.Lock()
        self._post_stop_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ws-stop-post")
        self._stopping_posts: set[int] = set()      # посты с «Стоп» в очереди или в работе (повторы не считаются)
        self._stopping_posts_lock = threading.Lock()
        # посты с заказом в очереди или в работе: заказ ещё не встал на пистолет, а повторный Enter не должен открыть
        # окно основания (preset ходит в журнал и в линию — главный поток успевает обработать клавишу раньше)
        self._presetting: set[int] = set()

        self.title = QLabel(config.get("station", "АЗС"))
        self.title.setObjectName("logo")
        self.date_label = QLabel(datetime.now().strftime("%d.%m.%Y"))
        self.date_label.setObjectName("date")
        self.shift_label = ElidedLabel()                    # «Смена № 12 · старший: … · оператор: …»
        self.tank_strip = TankStrip()
        self.gauges, self.tank_journal = gauges, tank_journal
        self.tank_strip.setVisible(bool(config.get("tanks")) if gauges is not None else has_stock(config))
        self.btn_exit = QPushButton("Выход")
        self._tanks_at: float | None = None                # когда полоса обновлялась в последний раз
        self._tanks_stale = True                           # после налива — обновить при ближайшем tick()
        self.posts = PostList()
        self.basket = Basket()
        self.panel = PostPanel(station, journal)
        self.panel.bases = self.bases
        self.pdf_dir = "data"                               # куда писать PDF акта (тесты подменяют)
        self.launcher = subprocess.Popen                    # запуск внешних программ («Калькулятор»); тесты подменяют
        self.status = StatusLine()
        self.overlay = Overlay(self)                        # создан после остальных — лежит поверх

        # каркас по макету: шапка -> резервуары -> зона 50/50 (ТРК + корзина | операции) -> статусбар внизу
        self.trk_block = QFrame()
        self.trk_block.setObjectName("trkBlock")
        tl = QVBoxLayout(self.trk_block)
        tl.setContentsMargins(px(8), px(8), px(8), px(8))
        tl.addWidget(self.posts, 1)                         # строки ТРК делят высоту поровну
        self.cart = QFrame()
        self.cart.setObjectName("cart")
        cl = QVBoxLayout(self.cart)
        cl.setContentsMargins(px(10), px(8), px(10), px(6))
        cl.addWidget(self.basket)
        left = QVBoxLayout()
        left.setSpacing(px(12))
        left.addWidget(self.trk_block, 1)
        left.addWidget(self.cart, 0)
        body = QHBoxLayout()
        body.setContentsMargins(px(16), px(12), px(16), px(12))
        body.setSpacing(px(12))
        body.addLayout(left, 1)                             # колонки строго 50/50
        self.panel.extra_box.layout().addStretch(1)
        self.panel.extra_box.layout().addWidget(self.btn_exit)  # «Выход» — в нижнем правом углу
        body.addWidget(self.panel, 1)
        self.header_sep = QLabel("·")
        self.topbar = QFrame()
        self.topbar.setObjectName("topbar")
        header = QHBoxLayout(self.topbar)                   # шапка: «АЗС» · дата · смена, старший
        header.setContentsMargins(px(16), px(6), px(16), px(6))
        header.setSpacing(px(16))
        header.addWidget(self.title)
        header.addWidget(self.date_label)
        header.addWidget(self.header_sep)
        header.addWidget(self.shift_label, 1)               # длинная подпись сокращается «…», шапку не раздвигает
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.topbar)
        root.addWidget(self.tank_strip)                     # резервуары — на всю ширину окна
        root.addLayout(body, 1)
        root.addWidget(self.status)                         # статусбар прижат к низу

        self.posts.chosen.connect(self.select)
        self.panel.operation.connect(self.do_operation)
        self.panel.nozzle_changed.connect(self._nozzle_changed)
        self.status.history_requested.connect(self.show_history)
        self.panel.page_requested.connect(self.open_page)
        self.panel.look_requested.connect(self.set_look)
        self.tank_strip.chosen.connect(lambda: self.open_page("Резервуары подробно"))
        self.tank_strip.menu_requested.connect(self._tank_menu)
        self.btn_exit.clicked.connect(self.request_exit)
        self.overlay.strip.chosen.connect(self._pick_from_strip)
        self.events.connect(self._on_event)
        self.op_done.connect(self._op_done)
        self.pick_done.connect(self._take_pick)
        station.on_event = lambda kind, data: self.events.emit(kind, data)
        # касса: службу создаёт и останавливает главное меню; здесь — чеки и сообщения
        self.kassa = kassa
        self.shift = shift
        if shift is not None:
            station.sales_open = shift_gate(shift)           # закрытая смена: Station отказывает в заказе и пуске
        self.session = session                              # None — старый режим «всё разрешено»
        self._kkt_text = "Касса"                            # подпись индикатора кассы (у эмулятора — с пометкой)
        self._update_shift_label()
        self.receipts: FuelReceipts | None = None
        self._kassa_shift: int | None = None                # последняя известная смена кассы
        self.kassa_events.connect(self._on_kassa)
        if kassa is not None:
            self.receipts = FuelReceipts(config, ReceiptJournal(journal), kassa,
                                         shifts=shift.sj if shift is not None else None, who=self._who())
            self.receipts.on_event = lambda kind, data: self.kassa_events.emit(kind, data)
            kassa.on_event = lambda kind, data: self.kassa_events.emit(kind, data)
            self._restore_receipts()
            if is_emulator(kassa):                          # чеки НЕ фискальные: один раз жёлтым при входе в «Управление»
                self._kkt_text = EMUL_INDICATOR
                self.board.post("kassa:emul", Level.YELLOW, EMUL_WARNING, None, now=self.clock(), ttl=ONCE_SECONDS)
                self.status.set_indicator("kkt", self._kkt_text, self.status.indicator_state("kkt"))
            kassa.refresh()                                 # первый опрос мог прийти, когда окна ещё не было

        self.gauge_events.connect(self._on_gauge)
        if gauges is not None:                              # служба уровнемеров принадлежит меню и переживает окно
            gauges.on_event = lambda kind, data: self.gauge_events.emit(kind, data)
            for a in gauges.alarms():                       # тревоги, возникшие до окна
                self.board.post(f"tank:{a.tank}:{a.kind}", _alarm_level(a), a.text, None, now=self.clock())
            gauges.refresh()

        self.basis_dialog: BasisDialog | None = None        # шаг 1 заказа: основание (тоже без блокировки)
        self.order_dialog: OrderDialog | None = None        # открыт без блокировки (open()), тесты им управляют
        self.emergency_dialog: EmergencyDialog | None = None    # «Аварийный сброс заказа» (тоже open())
        self.move_dialog: MoveDialog | None = None              # «Перенос заказа на» (тоже open())
        self.settle_dialog: SettleDialog | None = None          # «Расчёт» постоплаты (тоже open())
        self._moves = 0                                     # номер переноса — уникальный ключ записи в истории
        self._picks: dict[int, tuple] = {}                  # пост -> (пистолет, «receipt» / «no_receipt»): выбор при недоливе
        self._emergency_at: dict[int, float] = {}           # пост -> когда поставлено «верните клиенту»
        self.setFocusPolicy(Qt.StrongFocus)
        for b in self.findChildren(QPushButton) + self.findChildren(QAbstractScrollArea):
            if not self.overlay.isAncestorOf(b):            # клавиши получает главное окно, а не виджет в фокусе
                b.setFocusPolicy(Qt.NoFocus)
                if isinstance(b, QAbstractScrollArea):
                    b.viewport().setFocusPolicy(Qt.NoFocus)
        self.overlay.closed.connect(self.setFocus)
        self.posts.activated.connect(self._row_activated)
        self.panel.order_requested.connect(self.open_order)

        # Ctrl+F9 «Стоп все» — на всём приложении: и при открытом втором окне (окно заказа — свой ярлык)
        self.stop_all_shortcut = QShortcut(STOP_ALL_KEY, self)
        self.stop_all_shortcut.setContext(Qt.ApplicationShortcut)
        self.stop_all_shortcut.activated.connect(lambda: self.do_operation("stop_all"))
        self.stop_all_shortcut.activatedAmbiguously.connect(lambda: self.do_operation("stop_all"))

        self._relook_own()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.refresh()
        self.select(station.pumps()[0] if station.pumps() else 0)
        self.refresh_tanks(self.clock())
        self.timer.start(TICK_MS)

    # ---------- вид: тема и размер шрифта ----------

    def _relook_own(self) -> None:
        self.title.setFont(theme.px_font(18, bold=True))    # макет: «АЗС» 18 px, жирный, цвет logo
        self.date_label.setFont(base_font())
        self.date_label.setContentsMargins(0, 0, 0, 0)
        self.header_sep.setFont(base_font())
        self.header_sep.setObjectName("date")
        self.shift_label.setObjectName("shift")
        self.shift_label.setFont(base_font())
        self.shift_label.setContentsMargins(0, 0, 0, 0)
        self.btn_exit.setFont(theme.button_font(12))
        self.btn_exit.setMinimumWidth(px(96))
        self.setStyleSheet(build_qss())

    def set_look(self, name: str, large: bool) -> None:
        """Переключить тему и размер шрифта на лету, без перезапуска; выбор запоминается в data/ui_prefs.json."""
        theme.apply_theme(self, name, large)
        self._relook_own()
        for part in (self.posts, self.basket, self.panel, self.status, self.tank_strip, self.overlay):
            part.relook()
        self._tanks_stale = True
        self.refresh()
        self.updateGeometry()
        if self.prefs_path is not None:
            save_prefs({"theme": name, "large": large}, self.prefs_path)

    # ---------- обновление ----------

    def _views(self):
        st = self.station
        waiting = {p for p in st.pumps() if self.receipts is not None and self.receipts.waiting(p) is not None}
        views = []
        for p in st.pumps():
            nozzles = [n for n in st.nozzles if n.pump == p]
            unpaid = self.journal.unpaid(p)
            v = post_view(p, nozzles, p in st.blocked, p in st.disabled, self.bases, p in st.needs_check, p in waiting,
                          Decimal(str(unpaid["amount"])) if unpaid is not None else None)
            v.problem = " · ".join(t for t in (v.problem, tank_block_text(nozzles, st.blocked_tanks)) if t)
            views.append(v)
        return views

    def _shift_text(self) -> str:
        """Подпись смены в шапке; без службы смены — пустая."""
        if self.shift is None:
            return ""
        cur = self.shift.current()
        operator = self.session.full_name if self.session is not None else ""
        parts = [f"Смена № {cur.number}" if cur is not None else "Смена закрыта"]
        if cur is not None:
            parts.append(f"старший: {cur.opened_by}")
        if operator and not (cur is not None and operator.strip().casefold() == cur.opened_by.strip().casefold()):
            parts.append(f"оператор: {operator}")
        return " · ".join(parts)

    def _sales_open(self) -> bool:
        return self.shift is None or self.station.sales_open()

    def _update_shift_label(self) -> None:
        text = self._shift_text()
        if self.shift_label.text() != text:
            self.shift_label.setText(text)
        self.header_sep.setVisible(bool(text))

    def refresh(self) -> None:
        self._dirty = False
        self._update_shift_label()
        views = self._views()                       # один раз за кадр: в _views() запрос к журналу на каждый пост
        self.posts.set_views(views)
        self.panel.update_for(self.selected, self.posts.view_of(self.selected), self._sales_open())
        self._update_basket()
        if self.overlay.isVisible():
            self.overlay.strip.set_views(views)

    def _update_basket(self) -> None:
        """Корзина показывает заказ ГСМ выбранного поста (в том числе удержанный до «Пуск»)."""
        nz = next((n for n in self.station.nozzles if n.pump == self.selected and n.order is not None), None)
        if nz is None:
            self.basket.show_order(self.selected, "", None)
            return
        o = nz.order
        self.basket.show_order(self.selected, o.payment, OrderLine(nz.fuel, o.price or nz.price, o.kind, o.value,
                                                                 pricing=o.pricing))

    def refresh_tanks(self, now: float) -> None:
        """Полоса резервуаров и сообщения о малом остатке; ошибка в настройках — красное сообщение, не падение."""
        self._tanks_at, self._tanks_stale = now, False
        if self.gauges is not None:
            self._gauge_tanks()
            return
        if not has_stock(self.config):
            return
        try:
            views = tank_views(self.config, self.journal, {b.name for b in self.bases if b.tech},
                               int(self.settings["fill_limit"]))
        except Exception:  # noqa: BLE001 — испорченная запись резервуара в config.json
            self.tank_strip.set_error()
            self.board.post("tanks", Level.YELLOW, ERROR_TEXT, None, now=now)
            return
        self.board.clear("tanks")
        self.tank_strip.set_views(views)

    def _gauge_tanks(self) -> None:
        """Полоса резервуаров из показаний службы уровнемеров (из кэша, без опроса)."""
        blocked = self.tank_journal.blocked() if self.tank_journal is not None else set(self.station.blocked_tanks)
        try:
            views = views_from_readings(self.config, self.gauges.readings(), self.gauges.alarms(), blocked,
                                        int(self.settings["fill_limit"]))
        except Exception:  # noqa: BLE001 — испорченная запись резервуара в config.json
            self.tank_strip.set_error()
            self.board.post("tanks", Level.YELLOW, ERROR_TEXT, None, now=self.clock())
            return
        self.board.clear("tanks")
        self.tank_strip.set_views(views)
        page = self.overlay.body                            # открытая «Резервуары подробно» обновляется вместе с полосой
        if isinstance(page, TanksDetailPage):
            page.update_view()

    def _on_gauge(self, kind: str, data) -> None:
        if kind == "reading":
            self._gauge_tanks()
        elif kind == "alarm":
            self.board.post(f"tank:{data.tank}:{data.kind}", _alarm_level(data), data.text, None, now=self.clock())
            self._gauge_tanks()
        elif kind == "alarm_clear":
            if data[1] == "offline" and self.board.has(f"tank:{data[0]}:offline"):
                self.board.post(f"tank:{data[0]}:link_ok", Level.GREEN,
                                f"Резервуар {data[0]}: связь с уровнемером восстановлена", None, now=self.clock())
            self.board.clear(f"tank:{data[0]}:{data[1]}")
            self._gauge_tanks()

    def _tank_menu(self, tank: int, pos) -> None:
        """Правый щелчок по плашке: блокировка / разблокировка резервуара."""
        if self.tank_journal is None:
            return
        if tank_block_menu(tank in self.tank_journal.blocked(), pos):     # то же меню, что у строки «подробно»
            self.toggle_tank_block(tank)

    def toggle_tank_block(self, tank: int) -> None:
        """Заблокировать резервуар (с вопросом) или снять блокировку; пистолеты резервуара — в `Station`."""
        tj = self.tank_journal
        if tj is None:
            return
        if not allowed(self.session, "tank_block", f"резервуар {tank}"):
            self.board.post(f"tank:{tank}:block", Level.GREY, deny_text("tank_block"), None, now=self.clock())
            return
        try:
            if tank in tj.blocked():
                tj.unblock(tank, self._tank_user())
            else:
                if not type(self).ask_yes(self, f"Заблокировать резервуар {tank}? "
                                                "Пистолеты резервуара не будут отпускать топливо."):
                    return
                tj.block(tank, self._tank_user())
        except Exception as e:  # noqa: BLE001 — запись в базу не удалась: станцию не трогаем, оператору видно
            traceback.print_exc()
            self.board.post(f"tank:{tank}:block", Level.YELLOW, f"Резервуар {tank}: блокировка не записана — {e}",
                            None, now=self.clock())
            return
        self.board.clear(f"tank:{tank}:block")
        self.station.set_blocked_tanks(tj.blocked())
        if self.gauges is not None:
            self.gauges.refresh()
        self.refresh_tanks(self.clock())
        self.refresh()

    def _who(self) -> Callable[[], tuple[str, str]] | None:
        """Кассир без смены — вошедший пользователь (None — старый режим, кассир из настроек)."""
        s = self.session
        return None if s is None else (lambda: (s.full_name, s.inn))

    def _tank_user(self) -> str:
        if self.session is not None and self.session.user is not None:
            return self.session.full_name
        cashier = self.shift.cashier() if self.shift is not None else None
        return cashier[0] if cashier else str(self.settings.get("cashier") or "")

    def _receipt_for(self, row: dict) -> None:
        """Налив записан и оплачен (или без постоплаты): запись о чеке; сбой — красное сообщение."""
        if self.receipts is None:
            return
        try:
            self.receipts.on_fill(row)
        except Exception as e:  # noqa: BLE001 — запись о чеке не создалась: оператор должен это видеть
            traceback.print_exc()
            pump = row.get("pump")
            self.board.post(f"receipt:fill:{row.get('id')}", Level.RED,
                            f"ТРК {pump}: чек не создан — {e}" if pump is not None else f"Чек не создан — {e}",
                            pump, now=self.clock())

    def _auto_closed(self, nz, row: dict) -> None:
        """Недолив закрыт программой по сроку: деньги клиенту ещё никто не вернул — красное, как после аварийного
        сброса (минута или до нового заказа). Скрытое основание (приложение) возвращает само."""
        basis = next((b for b in self.bases if b.name == row.get("payment")), None)
        if row.get("auto_closed") != "1" or row.get("underfilled") != "1" or (basis is not None and basis.hidden):
            return
        refund = Decimal(str(row.get("refund") or 0))
        if refund <= 0:
            return
        now = self.clock()
        self.board.post(f"emergency:{nz.pump}", Level.RED,
                        f"ТРК {nz.pump}: недолив закрыт автоматически — верните клиенту {fmt_money(refund)} ₽",
                        nz.pump, now=now)
        self._emergency_at[nz.pump] = now

    def _apply_pick(self, row: dict, pick: str) -> None:
        """Выбор оператора на посту с недоливом: запись о чеке этой строки ждёт выбора — «Чек» / «Без чека»."""
        if self.receipts is None:
            return
        waiting = self.receipts.journal.waiting(row["pump"])
        if waiting is None or waiting["fill_id"] != row["id"]:
            return                                              # чек сразу ушёл в кассу или не нужен
        if pick == "receipt":
            self.receipts.print_receipt(waiting["id"])
        else:
            self.receipts.no_receipt(waiting["id"])

    def _on_event(self, kind: str, data) -> None:
        if kind == "io":                     # обмен по линии — не повод перерисовывать
            return
        if kind == "nozzle_up":              # снят пистолет: короткий сигнал оператору
            if self.settings["beep_on_lift"]:
                sound.beep()
            return
        if kind == "fill":
            self.panel.mark_last_stale()
            if self.gauges is not None:
                self.gauges.refresh()                       # математический уровнемер пересчитает остаток
            else:
                self._tanks_stale = True
            nz, row = data if isinstance(data, tuple) else (None, {})
            back = row.get("cash_return") if row.get("counter_check") == EMERGENCY_CHECK else None
            if nz is not None and back is not None and back > 0:
                now = self.clock()
                self.board.post(f"emergency:{nz.pump}", Level.RED,
                                f"ТРК {nz.pump}: аварийный сброс — верните клиенту {fmt_money(back)} ₽", nz.pump,
                                now=now)
                self._emergency_at[nz.pump] = now
            pick = self._take_pick(nz)
            if nz is not None and pick is None:
                self._auto_closed(nz, row)
            if row:
                if pick is not None and row.get("underfilled") == "1" and row.get("payment") in cashless_names(self.bases):
                    self.journal.mark_refund(row["id"], self._tank_user())     # «Чек» / «Без чека» — возврат клиенту сделан
                self._receipt_for(row)
                if pick is not None:
                    self._apply_pick(row, pick)
        elif kind == "order":
            if data.order is None:
                self._take_pick(data)                           # продажа закрыта без налива — выбор не нужен
            if data.order is not None and self._emergency_at.pop(data.pump, None) is not None:
                self.board.clear(f"emergency:{data.pump}")      # новый заказ на посту — возврат уже не актуален
        elif kind == "moved":
            src, dst = data
            self._moves += 1
            self.board.post(f"moved:{self._moves}", Level.GREEN,
                            f"Заказ перенесён с ТРК {src.pump} на ТРК {dst.pump}", dst.pump, now=self.clock())
            self.select(dst.pump)
        elif kind == "link_back":
            pump, text = data
            self.board.clear(f"link_back:{pump}")           # повторное восстановление — снова в истории
            self.board.clear(f"link_ok:{pump}")             # зелёное «восстановлена» не нужно: есть красное
            self.board.post(f"link_back:{pump}", Level.RED, text, pump, now=self.clock())
        elif kind == "reset_stuck":
            nz, text = data
            self.board.post(f"reset_stuck:{nz.pump}", Level.RED, text, nz.pump, now=self.clock())
        elif kind == "reset_sent":
            nz, text = data
            self.board.post(f"reset_sent:{nz.pump}", Level.YELLOW, text, nz.pump, now=self.clock())
        elif kind == "after_emergency":
            nz, _row = data
            self.board.post(f"after_emergency:{nz.pump}", Level.RED,
                            f"ТРК {nz.pump}: колонка передала налив после аварийного сброса — "
                            f"сверьте с записью оператора", nz.pump, now=self.clock())
        elif kind == "post":
            if data not in self.station.needs_check:            # «Старт» снял отметку — сообщения сняты
                for k in ("link_back", "reset_sent", "reset_stuck", "after_emergency"):
                    self.board.clear(f"{k}:{data}")
        elif kind == "error":                # сбой автозакрытия / опроса: опрос продолжается, оператор видит
            nz, text = data
            pump = nz.pump if nz is not None else None
            self.board.post(f"op:{pump if pump is not None else 'poll'}", Level.RED, text, pump, now=self.clock())
        self._dirty = True

    def tick(self, now: float | None = None) -> None:
        """Раз в 500 мс: сообщения станции, строка сообщений, подсветка поста, часы."""
        now = self.clock() if now is None else now
        dt = datetime.now()
        check_station(self.board, self.station, dt, now, int(self.settings["stale_minutes"]))
        for pump, at in list(self._emergency_at.items()):
            if now - at >= EMERGENCY_SECONDS:
                del self._emergency_at[pump]
                self.board.clear(f"emergency:{pump}")
        if self.shift is not None:
            self._shift_messages(now)
        self._clock_messages(now)
        if self.board.has("exit"):                  # «Выход невозможен» — по текущим операциям, не по снимку
            self._post_exit(self.active_operations(), now)
        msg, n, total = self.board.current(now)
        self.status.show_message(msg, n, total)
        self.posts.highlight(msg.pump if msg is not None else None)
        self.status.set_clock(dt.strftime("%H:%M:%S"))
        date = dt.strftime("%d.%m.%Y")
        if self.date_label.text() != date:
            self.date_label.setText(date)
        self._update_shift_label()
        if any(n.close_left is not None for n in self.station.nozzles):
            self._dirty = True                      # на посту идёт отсчёт автозакрытия
        if self._tanks_stale or (self.gauges is None and (self._tanks_at is None or now - self._tanks_at >= TANKS_EVERY)):
            self.refresh_tanks(now)
        if self._dirty:
            self.refresh()

    def _clock_messages(self, now: float) -> None:
        """Красное сообщение о каждом переводе системного времени за этот запуск (мягкий режим: ничего не блокируется)."""
        if self.clockwatch is None:
            return
        for event in self.clockwatch.session_events:
            if event.id not in self._clock_posted:
                self._clock_posted.add(event.id)
                self.board.post(f"clock:{event.id}", Level.RED, event.message, None, now=now)

    def _shift_messages(self, now: float) -> None:
        """Красное «смена закрыта», пока закрыта (открыли — зелёное «смена открыта»); жёлтое — смена ККТ не
        открылась при открытии смены."""
        cur = self.shift.current()
        if cur is None:
            self.board.post("shift:closed", Level.RED, SHIFT_CLOSED_TEXT, None, now=now)
        elif self.board.has("shift:closed"):
            self.board.clear("shift:closed")
            self.board.post("shift:opened", Level.GREEN, f"Смена № {cur.number} открыта", None, now=now)
        if cur is not None and cur.kassa_note:
            if not self.board.has("shift:kassa"):           # жёлтое — один раз, дальше в истории
                self.board.post("shift:kassa", Level.YELLOW, KASSA_NOTE.format(text=cur.kassa_note), None, now=now,
                                ttl=ONCE_SECONDS)
        else:
            self.board.clear("shift:kassa")

    def _shift_period(self) -> tuple[datetime, datetime] | None:
        """Период акта техотпуска: текущая смена (с открытия), иначе последняя закрытая, иначе — по умолчанию."""
        if self.shift is None:
            return None
        cur = self.shift.current()
        if cur is not None:
            return datetime.fromisoformat(cur.opened_at), datetime.now().replace(microsecond=0)
        last = self.shift.sj.last_closed()
        if last is not None:
            return datetime.fromisoformat(last.opened_at), datetime.fromisoformat(last.closed_at)
        return None

    def _shift_stats(self) -> QWidget:
        """«Статистика смены»: отчёт текущей (или последней закрытой) смены, только просмотр."""
        svc = self.shift
        shown = svc.current() or svc.sj.last_closed()
        if shown is None:
            return QLabel(NO_SHIFTS_TEXT)

        def build() -> str:
            now = svc.clock_now()
            return to_html(shift_doc(shift_report(svc.sj, self.journal, self.config, shown, now),
                                     self.config.get("station", "АЗС"), now=now, config=self.config))

        view = ReportView(build)
        view.back.connect(self.overlay.close_overlay)
        view.rebuild()
        return view

    # ---------- выбор и операции ----------

    def select(self, pump: int) -> None:
        self.selected = pump
        self.posts.mark_selected(pump)
        self.panel.update_for(pump, self.posts.view_of(pump), self._sales_open())
        self._update_basket()

    def run(self, fn, *args, pump: int | None = None) -> None:
        """Операция станции в рабочем потоке (окно не замирает, порядок команд сохраняется).

        Любая ошибка (отказ, линия, порт) — красное сообщение op:{pump}, а не исключение."""
        self._pool.submit(self._job(fn, args, pump))

    def _job(self, fn, args, pump: int | None, after: Callable[[], None] | None = None):
        key = f"op:{pump if pump is not None else 'all'}"

        def job():
            err = None
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001 — показать оператору
                err = str(e) or e.__class__.__name__
                if not isinstance(e, (ProtocolError, Rejected)):
                    traceback.print_exc()
            finally:
                if after is not None:
                    after()
            self.op_done.emit(pump, key, err)
        return job

    def stop_all(self) -> None:
        """«Стоп все» в своём потоке, мимо очереди операций; пока идёт — повторные нажатия не считаются."""
        if not self._stopping.acquire(blocking=False):
            return
        try:
            self._stop_pool.submit(self._job(self.station.stop_all, (), None, after=self._stopping.release))
        except RuntimeError:                    # исполнитель уже остановлен (окно закрывается)
            self._stopping.release()

    def stop_post(self, pump: int) -> None:
        """«Стоп» поста — на своём аварийном потоке, мимо очереди операций и мимо «Стоп все».

        Пока «Стоп» этого поста в очереди или в работе, повторные нажатия игнорируются."""
        with self._stopping_posts_lock:
            if pump in self._stopping_posts:
                return
            self._stopping_posts.add(pump)

        def done():
            with self._stopping_posts_lock:
                self._stopping_posts.discard(pump)
        try:
            self._post_stop_pool.submit(self._job(self.station.stop_post, (pump,), pump, after=done))
        except RuntimeError:                    # исполнитель уже остановлен (окно закрывается)
            done()

    def _op_done(self, pump, key, err) -> None:
        if err is None:
            self.board.clear(key)
        else:
            self.board.post(key, Level.RED, err, pump, now=self.clock())
        self._dirty = True
        self.tick()

    def wait_idle(self) -> None:
        """Для тестов: дождаться выполнения поставленных операций и обработать события Qt."""
        self._stop_pool.submit(lambda: None).result()
        self._post_stop_pool.submit(lambda: None).result()
        self._pool.submit(lambda: None).result()
        QApplication.processEvents()

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if self.overlay.isVisible():
            self.overlay.fit()

    def open_page(self, name: str) -> None:
        """Пункт правой колонки -> страница второго окна (или внешняя программа)."""
        if name == "Калькулятор":
            self.launcher("calc.exe")
            return
        if name == "Продажи":
            body = SalesPage(self.journal, self.config, self.bases, load_tanks(self.config, self.tank_journal),
                             self._shift_period(), self.config.get("station", "АЗС"), self._tank_user(), self.pdf_dir)
        elif name == "Блокнот оператора":
            body = BloknotPage(self.settings["bloknot"], self._bloknot_error, self._bloknot_saved)
        elif name == "Акт технологического отпуска":
            body = ActPage(self.journal, tech_basis(self.bases).name, self.config.get("station", "АЗС"),
                           self.pdf_dir, shift_period=self._shift_period())
        elif name == "Справка по клавишам":
            body = HelpPage()
        elif name == "Чеки":
            who = self.shift.cashier() if self.shift is not None else None     # старший открытой смены
            if who is None and self.session is not None:
                who = (self.session.full_name, self.session.inn)               # без смены — вошедший
            cashier, inn = who or (self.settings["cashier"], self.settings["cashier_inn"])
            body = KassaPage(self.kassa, self.receipts, cashier, inn,
                             ask_yes=lambda text: type(self).ask_yes(self, text),
                             ask_amount=lambda text: type(self).ask_amount(self, text))
            name = "Касса"
        elif name == "Резервуары подробно" and self.gauges is not None and self.tank_journal is not None:
            body = TanksDetailPage(self.config, self.gauges, self.tank_journal, int(self.settings["fill_limit"]),
                                   self._tank_user, self.toggle_tank_block,
                                   {b.name for b in self.bases if b.tech}, self.journal)
        elif name == "Статистика смены" and self.shift is not None:
            body = self._shift_stats()
        elif name == "Инкассация" and self.shift is not None:
            type(self).edit_cash(self, self.shift, self.config, self.journal)
            return
        else:
            return
        self.overlay.open(name, body)
        self.overlay.strip.set_views(self._views())

    def _pick_from_strip(self, pump: int) -> None:
        self.overlay.close_overlay()
        self.select(pump)

    def _bloknot_error(self, msg: str) -> None:
        self.board.post("bloknot", Level.YELLOW, msg, None, now=self.clock())
        self._dirty = True

    def _bloknot_saved(self) -> None:
        self.board.clear("bloknot")
        self._dirty = True

    def shutdown(self) -> None:
        """Сохранить блокнот и остановить исполнителя операций; можно вызывать повторно.

        Нужен, когда окно встроено в главное меню и его closeEvent не приходит."""
        self.timer.stop()                                   # закрытое окно не обновляется
        if self.kassa is not None:                          # служба кассы может пережить окно (её хозяин — меню):
            self.kassa.on_event = lambda kind, data: None   # её события в удалённое окно не идут
        if self.receipts is not None:
            self.receipts.on_event = lambda kind, data: None
        if self.gauges is not None:                         # служба уровнемеров — хозяин меню; события в окно не идут
            self.gauges.on_event = lambda kind, data: None
        try:
            self.overlay.close_overlay()                    # блокнот сохраняется
        finally:
            self._stop_pool.shutdown(wait=True)
            self._post_stop_pool.shutdown(wait=True)
            self._pool.shutdown(wait=True)

    def emergency_posts(self) -> set[int]:
        """Посты с напоминанием «аварийный сброс — верните клиенту» на доске."""
        return set(self._emergency_at)

    def active_operations(self) -> list[str]:
        """Незавершённые операции, при которых выход из «Управления» запрещён (общая active_operations) и открытые
        окна приёма топлива: незаписанный приём не должен пропасть при выходе или применении настроек."""
        return (active_operations(self.station, self.receipts)
                + [f"Резервуар {n} — приём" for n in open_receipts(self.window())])

    # ---------- касса ----------

    @staticmethod
    def _receipt_text(pump, text: str) -> str:
        return f"ТРК {pump}: чек не напечатан — {text}" if pump is not None else f"Чек не напечатан — {text}"

    def _restore_receipts(self) -> None:
        """Чеки прошлого запуска: «в печати» — в «не напечатан»; все ненапечатанные — красными сообщениями."""
        self.receipts.journal.recover_after_restart()
        self.receipts.restore_missing()
        now = self.clock()
        for r in self.receipts.unprinted():
            if r["state"] == ERROR:
                self.board.post(f"receipt:{r['id']}", Level.RED, self._receipt_text(r["pump"], r["error_text"]),
                                r["pump"], now=now)

    def _kassa_status(self, st) -> None:
        now = self.clock()
        self._kassa_back(now)
        # касса ответила: «внимание» — нет бумаги или смена ККТ больше 24 часов
        self.status.set_indicator("kkt", self._kkt_text, "ok" if st.paper and not st.shift_over_24h else "warn")
        if st.paper:
            self.board.clear("kassa:paper")
        else:
            self.board.post("kassa:paper", Level.RED, "Кончилась бумага в кассе", None, now=now)
        if st.shift_over_24h:
            self.board.clear("kassa:z_soon")
            self.board.post("kassa:24h", Level.RED, "Смена на кассе больше 24 часов — снимите Z-отчёт", None,
                            now=now)
        elif st.shift_open and st.shift_hours >= Z_SOON_HOURS:
            self.board.clear("kassa:24h")
            self.board.post("kassa:z_soon", Level.YELLOW, TEXT_Z, None, now=now)
        else:
            self.board.clear("kassa:24h")
            self.board.clear("kassa:z_soon")
        if st.shift_open:
            self._kassa_shift = st.shift_no

    def _kassa_back(self, now: float) -> None:
        """Касса ответила: снять «Касса не отвечает»; если оно было — зелёное «связь восстановлена»."""
        if self.board.has("kassa:link"):
            self.board.clear("kassa:link")
            self.board.post("kassa:link_ok", Level.GREEN, "Связь с кассой восстановлена", None, now=now)

    def _kassa_offline(self, now: float) -> None:
        self.board.post("kassa:link", Level.RED, "Касса не отвечает", None, now=now)
        self.status.set_indicator("kkt", self._kkt_text, "bad")

    def _on_kassa(self, kind: str, data) -> None:
        now = self.clock()
        if kind == "status":
            self._kassa_status(data)
        elif kind == "offline":
            self._kassa_offline(now)
        elif kind == "error":
            _name, err = data
            if err.code in ("offline", "timeout"):
                self._kassa_offline(now)
            elif err.code == "no_paper":
                self.board.post("kassa:paper", Level.RED, "Кончилась бумага в кассе", None, now=now)
        elif kind == "done":
            name, res = data
            self._kassa_back(now)
            self.board.clear("kassa:paper")
            self.status.set_indicator("kkt", self._kkt_text, "ok")
            shift = getattr(res, "shift", None)
            if name == "close_shift":
                self._kassa_shift = None
                self.board.post("kassa:info", Level.GREEN, f"Z-отчёт снят, смена № {shift} закрыта", None, now=now)
            elif name in ("sell", "open_shift", "cash_in", "cash_out") and shift and shift != self._kassa_shift:
                self._kassa_shift = shift                   # смену открыла команда (или сам первый чек)
                self.board.post("kassa:info", Level.GREEN, f"Касса: открыта смена № {shift}", None, now=now)
            self.kassa.refresh()                            # состояние смены — сразу после документа
        elif kind == "failed":
            rid, pump, text = data
            self.board.post(f"receipt:{rid}", Level.RED, self._receipt_text(pump, text), pump, now=now)
        elif kind in ("printed", "cleared"):
            self.board.clear(f"receipt:{data}")
        self._dirty = True

    def receipt_choice(self, pump: int, print_it: bool) -> bool:
        """«Чек» / «Без чека» за прошлый налив поста; False — пост чека не ждёт."""
        rid = self.receipts.waiting(pump) if self.receipts is not None else None
        if rid is None:
            return self._close_awaiting(pump, print_it)
        if print_it:
            self.receipts.print_receipt(rid)
        else:
            self.receipts.no_receipt(rid)
        self._dirty = True
        self.tick()
        return True

    def _close_awaiting(self, pump: int, print_it: bool) -> bool:
        """«Чек» / «Без чека» на посту с недоливом: продажа закрывается по факту (как «Отменить заказ»), выбор
        применяется к записи о чеке, когда придёт событие «fill» этого поста."""
        nz = self.panel.awaiting_nozzle(pump)
        if nz is None or (not print_it and not self.panel.allow_no_receipt(nz)):
            return False
        self._picks[pump] = (nz, "receipt" if print_it else "no_receipt")

        def close():
            try:
                self.station.cancel(nz)
            finally:       # события «fill» / «order» уже в очереди окна раньше этого сигнала; не потреблён — снять
                self.pick_done.emit(nz)
        self.run(close, pump=pump)
        return True

    def _take_pick(self, nz) -> str | None:
        """Выбор оператора для этого пистолета (и только для него); берётся один раз."""
        entry = self._picks.get(nz.pump) if nz is not None else None
        if entry is None or entry[0] is not nz:
            return None
        del self._picks[nz.pump]
        return entry[1]

    def _post_exit(self, ops: list[str], now: float) -> None:
        if ops:
            self.board.post("exit", Level.YELLOW, "Выход невозможен: " + "; ".join(ops), None, now=now)
        else:
            self.board.clear("exit")

    def confirm_exit(self) -> bool:
        """Выход возможен только без активных операций; иначе — красное «Выход невозможен: …», окно остаётся."""
        ops = self.active_operations()
        self._post_exit(ops, self.clock())
        if not ops:
            return True
        self._dirty = True
        self.tick()
        return False

    def request_exit(self) -> None:
        if self.confirm_exit():
            self.exit_requested.emit()

    def closeEvent(self, e) -> None:  # noqa: N802
        if not self.confirm_exit():                         # крестик / Alt+F4 — так же, как «Выход»
            e.ignore()
            return
        self.shutdown()
        super().closeEvent(e)

    def do_operation(self, name: str) -> None:
        st, pump = self.station, self.selected
        if name == "stop_all":
            self.stop_all()
        elif name == "start_all":
            self.run(st.start_all)
        elif pump >= 1:
            panel = self.panel
            if name == "start":
                nz = panel.held_nozzle(pump)
                if nz is not None:
                    self.run(st.allow, nz, pump=pump)
            elif name == "stop":                # «Стоп» = блокировка поста; на заблокированном — «Старт»
                if pump in st.disabled:         # отключённый пост: кнопка серая, F9 тоже ничего не делает
                    return
                if pump in st.blocked and not panel.pumping(pump):
                    self.run(st.unblock, pump, pump=pump)
                else:
                    self.stop_post(pump)
            elif name == "cancel_order":
                emergency = panel.emergency_nozzle(pump)
                if emergency is not None:           # нет связи: налитое — с дисплея ТРК, решает оператор
                    self.open_emergency(emergency)
                    return
                nz = panel.cancel_order_nozzle(pump)
                if nz is None:
                    return
                stop = nz.status.state == State.FUELING     # идёт налив — только после «Да»
                if stop and not type(self).ask_cancel(self, nz):
                    return
                confirm = nz.order is not None and nz.order.unverified and not stop
                if confirm and not type(self).ask_unverified(self, nz):
                    return
                self.run(st.cancel, nz, stop, confirm, pump=pump)
            elif name == "resume":
                nz = panel.resume_nozzle(pump)
                if nz is not None:
                    self.run(st.resume, nz, pump=pump)
            elif name == "move":
                nz = panel.held_nozzle(pump)
                if nz is not None and st.sales_open():
                    self.open_move(nz)
            elif name == "off":
                self.run(st.enable if pump in st.disabled else st.disable, pump, pump=pump)
            elif name == "settle":
                self.settle(pump)
            elif name == "reorder":
                self.reorder(pump)
            elif name in ("receipt", "no_receipt"):
                self.receipt_choice(pump, name == "receipt")

    # ---------- заказ и клавиши ----------

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.setFocus()

    def _row_activated(self, pump: int) -> None:
        self.select(pump)
        self.open_order(pump)

    def reorder(self, pump: int) -> None:
        """«Повторить заказ»: окно заказа на остаток последнего недолива, без выбора основания."""
        row = self.panel.last_row
        again = reorder_from(row) if row is not None and row["pump"] == pump else None
        if again is not None:
            basis = (next((b for b in self.bases if b.name == row["payment"] and not b.blocked), None)
                     or default_basis(operator_bases(self.bases)))
            self.open_order(pump, again[0], reorder=(basis, again[1], row["fuel"]))

    def open_order(self, pump: int | None = None, unit: Unit | None = None, full_tank: bool = False,
                   reorder: tuple | None = None) -> None:
        pump = self.selected if pump is None else pump
        nozzles = [n for n in self.station.nozzles if n.pump == pump]
        if (pump < 1 or not nozzles or self.order_dialog is not None or self.basis_dialog is not None
                or self.emergency_dialog is not None or self.move_dialog is not None
                or self.settle_dialog is not None or self.overlay.isVisible()):
            return
        if (unit is None and not full_tank and reorder is None and self.panel.awaiting_nozzle(pump) is not None
                and (self.receipts is None or self.receipts.journal.waiting(pump) is None)):
            self.receipt_choice(pump, True)             # Enter / «Заказ ГСМ» на посту с недоливом — «Чек»
            return
        waiting = self.receipts.journal.waiting(pump) if self.receipts is not None else None
        if waiting is not None:
            if waiting["receipt"] is None:              # налив без заказа: чек — только осознанной кнопкой
                self._red_op(pump, f"ТРК {pump}: выберите «Чек» или «Без чека» за налив без заказа")
            elif unit is None and not full_tank:        # Enter / «Заказ ГСМ» на посту, ждущем чека, — «Чек»
                self.receipt_choice(pump, True)
            else:
                self._red_op(pump, f"ТРК {pump}: сначала чек за прошлый налив")
            return
        if self.journal.unpaid(pump) is not None:       # налив постоплаты ждёт оплаты: вместо заказа — «Расчёт»
            self.settle(pump)
            return
        if self.shift is not None and not self.shift.is_open:     # чек за прошлый налив — и при закрытой смене
            self._red_op(pump, ORDER_REFUSED_TEXT)
            return
        if self._post_blocked(pump, nozzles):
            return
        if reorder is not None:
            self._open_order(self._live(nozzles), reorder[0], unit, full_tank, reorder[1], reorder[2])
            return
        self._open_basis(pump, nozzles, unit, full_tank)

    @staticmethod
    def _live(nozzles) -> list:
        """Пистолеты поста на связи: заказ — только на них (без связи — топливо в окне заказа не предлагается)."""
        return [n for n in nozzles if n.status.state != State.OFFLINE]

    def _red_op(self, pump: int, text: str) -> None:
        self.board.post(f"op:{pump}", Level.RED, text, pump, now=self.clock())
        self._dirty = True
        self.tick()

    def _post_blocked(self, pump: int, nozzles) -> bool:
        """Заказ уже есть или колонка занята — красное op:{pump}, окно не открывать."""
        why = None
        live = self._live(nozzles)
        if pump in self._presetting or any(n.order is not None for n in nozzles):
            why = f"ТРК {pump}: уже есть заказ"
        elif not live:
            why = f"ТРК {pump}: нет связи с колонкой — заказ не принимается"
        elif any(n.status.state not in (State.IDLE, State.CALLING) for n in live):
            why = f"ТРК {pump}: колонка занята"
        if why:
            self._red_op(pump, why)
        return why is not None

    def _open_basis(self, pump: int, nozzles, unit: Unit | None, full_tank: bool) -> None:
        shown = operator_bases(self.bases)               # скрытые и заблокированные основания оператору не показываются
        dlg = BasisDialog(self, pump, shown, default_basis(shown))
        dlg.stop_all_requested.connect(lambda: self.do_operation("stop_all"))
        self.basis_dialog = dlg
        dlg.finished.connect(lambda r, d=dlg: self._basis_finished(d, nozzles, unit, full_tank, r))
        dlg.open()

    def _basis_finished(self, dlg: BasisDialog, nozzles, unit: Unit | None, full_tank: bool, result: int) -> None:
        if self.basis_dialog is not dlg:                    # повторное завершение (двойной клик) — игнорировать
            return
        self.basis_dialog = None
        dlg.deleteLater()
        if result != QDialog.Accepted:
            self.setFocus()
            return
        if self._post_blocked(nozzles[0].pump, nozzles):    # пока выбирали основание, пост мог измениться
            self.setFocus()
            return
        self._open_order(self._live(nozzles), dlg.chosen, unit, full_tank)

    def _open_order(self, nozzles, basis, unit: Unit | None, full_tank: bool,
                    preset_text: str | None = None, fuel: str | None = None) -> None:
        order = OrderDialog(self, nozzles, basis, self.settings, unit, full_tank, preset_text, fuel,
                            discounts=basis_discounts(self.config, basis.name))
        order.stop_all_requested.connect(lambda: self.do_operation("stop_all"))
        order.back_requested.connect(lambda d=order: self._order_back(d, nozzles, unit, full_tank))
        self.order_dialog = order
        order.finished.connect(lambda r, d=order, nz=nozzles: self._order_finished(d, nz, r))
        order.open()

    def _order_back(self, order: OrderDialog, nozzles, unit: Unit | None, full_tank: bool) -> None:
        """«← Основание»: закрыть ввод без заказа и снова показать выбор основания для того же поста."""
        order.finished.disconnect()
        self.order_dialog = None
        order.done(QDialog.Rejected)
        order.deleteLater()
        self._open_basis(nozzles[0].pump, nozzles, unit, full_tank)

    def _order_finished(self, dlg: OrderDialog, nozzles, result: int) -> None:
        self.order_dialog = None
        dlg.deleteLater()
        self.setFocus()
        if result != QDialog.Accepted:
            return
        d = dlg.draft
        pump = nozzles[0].pump
        err = d.error()
        if err:                                     # не молча: оператор видит, почему заказа нет
            self._red_op(pump, f"ТРК {pump}: заказ не оформлен — {err}")
            return
        nz = (next((n for n in nozzles if n.fuel == d.fuel and n.status.state == State.CALLING), None)
              or next((n for n in nozzles if n.fuel == d.fuel), None))
        if nz is None:
            self._red_op(pump, f"ТРК {pump}: заказ не оформлен — нет пистолета {d.fuel}")
            return
        kind, value = d.as_preset()
        accepted = d.accepted_value() if d.cash else None
        self._presetting.add(nz.pump)
        self._pool.submit(self._job(partial(self.station.preset, pricing=d.as_pricing()),
                                    (nz, kind, value, None, d.basis.name, accepted, d.postpay), nz.pump,
                                    after=lambda p=nz.pump: self._presetting.discard(p)))

    def open_emergency(self, nz) -> None:
        """Окно «Аварийный сброс заказа» (без блокировки); запись — Station.emergency_close в потоке операций."""
        if (self.emergency_dialog is not None or self.order_dialog is not None or self.basis_dialog is not None
                or self.settle_dialog is not None):
            return
        dlg = EmergencyDialog(self, nz, self.station.emergency_prepaid(nz.order))
        dlg.stop_all_requested.connect(lambda: self.do_operation("stop_all"))
        self.emergency_dialog = dlg
        dlg.finished.connect(lambda r, d=dlg: self._emergency_finished(d, r))
        dlg.open()

    def _emergency_finished(self, dlg: EmergencyDialog, result: int) -> None:
        self.emergency_dialog = None
        dlg.deleteLater()
        self.setFocus()
        if result != QDialog.Accepted:
            return
        nz = dlg.nz
        self.run(self.station.emergency_close, nz, dlg.volume, dlg.amount, pump=nz.pump)

    def open_move(self, nz) -> None:
        """Окно «Перенос заказа на» (без блокировки); перенос — Station.move в потоке операций."""
        if (self.move_dialog is not None or self.emergency_dialog is not None or self.order_dialog is not None
                or self.basis_dialog is not None or self.settle_dialog is not None or self.overlay.isVisible()):
            return
        dlg = MoveDialog(self, self.station, nz)
        dlg.stop_all_requested.connect(lambda: self.do_operation("stop_all"))
        self.move_dialog = dlg
        dlg.finished.connect(lambda r, d=dlg: self._move_finished(d, r))
        dlg.open()

    def _move_finished(self, dlg: MoveDialog, result: int) -> None:
        self.move_dialog = None
        dlg.deleteLater()
        self.setFocus()
        if result != QDialog.Accepted or dlg.chosen is None:
            return
        pump, number = dlg.chosen
        self.run(self.station.move, dlg.src, pump, number, pump=dlg.src.pump)   # выбор ТРК — по событию moved

    def settle(self, pump: int) -> None:
        """Окно «Расчёт» (без блокировки) за налив постоплаты; оплата — Journal.settle, ровно один раз."""
        if (self.settle_dialog is not None or self.emergency_dialog is not None or self.order_dialog is not None
                or self.basis_dialog is not None or self.move_dialog is not None or self.overlay.isVisible()):
            return
        row = self.journal.unpaid(pump)
        if row is None:
            return
        dlg = SettleDialog(self, row, operator_bases(self.bases), self.settings)
        dlg.stop_all_requested.connect(lambda: self.do_operation("stop_all"))
        self.settle_dialog = dlg
        dlg.finished.connect(lambda r, d=dlg: self._settle_finished(d, r))
        dlg.open()

    def _settle_finished(self, dlg: SettleDialog, result: int) -> None:
        if self.settle_dialog is not dlg:                   # повторное завершение (двойное «Оплатить») — игнорировать
            return
        self.settle_dialog = None
        dlg.deleteLater()
        self.setFocus()
        if result != QDialog.Accepted:
            return
        row = self.journal.settle(dlg.row["id"], dlg.payment, dlg.accepted_cash)
        if row is None:                                     # уже оплачено (другое окно, другой клик)
            self._dirty = True
            self.refresh()
            return
        self._receipt_for(row)
        self.panel.mark_last_stale()
        self._dirty = True
        self.refresh()

    def _nozzle_changed(self) -> None:
        """Кран на имитаторе снят / повешен: состояние поста придёт с опросом, кнопки — сразу."""
        self._dirty = True
        self.refresh()

    def _neighbour(self, step: int = 0, edge: int | None = None) -> None:
        pumps = self.station.pumps()
        if not pumps:
            return
        if edge is not None:
            self.select(pumps[edge])
        elif self.selected in pumps:
            self.select(pumps[max(0, min(len(pumps) - 1, pumps.index(self.selected) + step))])
        else:
            self.select(pumps[0 if step > 0 else -1])

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if (self.overlay.isVisible() or self.order_dialog is not None or self.basis_dialog is not None
                or self.emergency_dialog is not None or self.move_dialog is not None
                or self.settle_dialog is not None):
            e.accept()                      # второе окно / окно заказа глотают клавиши
            return
        key, mods = e.key(), e.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        if key == Qt.Key_Escape and self.panel.more_open:       # Esc закрывает плитку «Ещё»
            self.panel.close_more()
        elif Qt.Key_0 <= key <= Qt.Key_9 and not ctrl:
            n = key - Qt.Key_0
            if n == 0 or n in self.station.pumps():
                self.select(n)
        elif ctrl and key in (Qt.Key_Up, Qt.Key_Down):     # имитатор: снять / повесить кран
            self.panel.emu_nozzle(up=key == Qt.Key_Up)
        elif key in (Qt.Key_Up, Qt.Key_Left):
            self._neighbour(-1)
        elif key in (Qt.Key_Down, Qt.Key_Right):
            self._neighbour(1)
        elif key == Qt.Key_Home:
            self._neighbour(edge=0)
        elif key == Qt.Key_End:
            self._neighbour(edge=-1)
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.open_order()
        elif key == Qt.Key_Slash:
            self.open_order(unit=Unit.LITERS)
        elif key == Qt.Key_F11:
            self.open_order(full_tank=True)
        elif key == Qt.Key_Space:
            self.do_operation("start")
        elif key == Qt.Key_F1 and mods & Qt.ShiftModifier:
            self.do_operation("move")
        elif key == Qt.Key_F9 and not ctrl:    # Ctrl+F9 — ярлык приложения (stop_all_shortcut)
            self.do_operation("stop")
        elif key in (Qt.Key_F12,):
            pass                            # режим пуска меняется только в настройках
        else:
            super().keyPressEvent(e)
            return
        e.accept()

    def show_history(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Сообщения")
        lay = QVBoxLayout(dlg)
        lst = QListWidget()
        for m in reversed(self.board.history()):
            lst.addItem(m.text)
        lay.addWidget(lst)
        btn = QPushButton("Закрыть")
        btn.clicked.connect(dlg.accept)
        lay.addWidget(btn)
        dlg.resize(560, 400)
        dlg.exec()
