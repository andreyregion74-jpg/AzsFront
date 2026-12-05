"""Окно «Смена» главного меню (разделы 5, 6, 11 спецификации): открытие и закрытие смены, сверка счётчиков,
реализация, страница «Отчёты» (`ReportsPage`); `ReportView` — просмотр отчёта для «Статистики смены».

Станцию, конфиг и кассу окно берёт у главного меню при каждом действии и не хранит («настройки без перезапуска»).
Чтение счётчиков идёт в рабочем потоке, команды ККТ — в службе кассы; ответы приходят в окно сигналами.
Вопросы оператору — статические `ask_open`, `ask_z`, `edit_cash`, `info` (в тестах подменяются)."""

from __future__ import annotations

import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget)

from ..bases import load_bases, shift_settings, ws_settings
from ..kassa.journal import ReceiptJournal
from ..levels.base import non_math_tanks
from ..levels.shift_tanks import shift_tanks
from ..levels.views import views_from_readings
from ..shift.cash import cash_summary, prev_to_next
from ..shift.journal import fills_of
from ..tanks import tank_views
from ..reports import pdf_out
from ..reports.files import reports_dir
from ..reports.doc import is_wide
from ..reports.html_out import to_html
from ..reports.period import Ctx, Period
from ..reports.shift_report import shift_doc, shift_report
from ..shift.model import Shift
from ..shift.service import NO_CASH_TEXT
from ..stationcfg import runtime
from ..users.rights import deny_text
from ..users.session import allowed
from . import theme
from .cashdialog import CashDialog
from .logindialog import LoginDialog
from .kassapage import ASK_Z
from .postmodel import fmt_liters, fmt_money
from .prefs import save_prefs, PREFS_PATH
from .pricesdialog import PricesDialog
from .reportspage import ReportsPage
from .pagepreview import PagePreview
from .shifttanks import ShiftTanksBlock, section_caption
from .tankspage import MeasureDialog

KASSA_NOTE = "Смена на кассе не открыта: {text} — касса откроет её с первым чеком"
REPORT_NOT_SAVED = "Сменный отчёт не сохранён: {text}"
Z_FAILED = "Z-отчёт не снят: {text}. Смена не закрыта"
NO_Z = "Смена на кассе закрыта — Z-отчёт не снимается"
READING = "Чтение счётчиков ТРК…"
OP_OPEN, OP_CLOSE = "Смена — открытие", "Смена — закрытие"     # идущий шаг — операция для «настроек без перезапуска»
OPENED = "Смена открыта"


def _dt(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M") if iso else ""


def _align(col: int, num: tuple[int, ...], mid: tuple[int, ...] = ()) -> Qt.AlignmentFlag:
    if col in num:
        return Qt.AlignRight | Qt.AlignVCenter
    return (Qt.AlignHCenter if col in mid else Qt.AlignLeft) | Qt.AlignVCenter


def kassa_note_text(note: str) -> str:
    """Жёлтое сообщение по `kassa_note` открытой смены (окно «Смена», доска рабочего места)."""
    return KASSA_NOTE.format(text=note)


class OpenDialog(LoginDialog):
    """«Открытие смены»: как окно входа — выбранный пользователь с верным паролем становится вошедшим и старшим."""

    TITLE, OK_TEXT = "Открытие смены", "ОТКРЫТЬ"

    def start_id(self) -> int | None:
        user = self.session.user
        return user.id if user is not None else super().start_id()


class LegacyOpenDialog(QDialog):
    """Старый режим (без пользователей): ФИО и ИНН кассира из настроек, только для чтения."""

    def __init__(self, parent, by: str, inn: str):
        super().__init__(parent)
        self.setWindowTitle("Открытие смены")
        self.by, self.inn = QLineEdit(by), QLineEdit(inn)
        self.by.setReadOnly(True)
        self.inn.setReadOnly(True)
        self.error_label = QLabel()
        self.error_label.setStyleSheet(f"color: {theme.tok('red_msg')[0]};")
        self.btn_ok, self.btn_cancel = QPushButton("ОТКРЫТЬ"), QPushButton("ОТМЕНА")
        form = QFormLayout()
        form.addRow("Старший смены (ФИО)", self.by)
        form.addRow("ИНН", self.inn)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.btn_ok)
        row.addWidget(self.btn_cancel)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.error_label)
        lay.addLayout(row)
        self.btn_ok.clicked.connect(self._ok)
        self.btn_cancel.clicked.connect(self.reject)

    def values(self) -> tuple[str, str]:
        return self.by.text().strip(), self.inn.text().strip()

    def _ok(self) -> None:
        by, inn = self.values()
        if not by:
            self.error_label.setText("Укажите старшего смены")
        elif inn and not (len(inn) == 12 and inn.isascii() and inn.isdigit()):
            self.error_label.setText("ИНН — 12 цифр")
        else:
            self.accept()


def ask_open(parent, session) -> bool:
    """Окно «Открытие смены»; True — выбранный пользователь вошёл (он и есть старший смены)."""
    return OpenDialog(parent, session).exec() == QDialog.Accepted


def ask_open_legacy(parent, by: str, inn: str) -> tuple[str, str] | None:
    dlg = LegacyOpenDialog(parent, by, inn)
    return dlg.values() if dlg.exec() == QDialog.Accepted else None


def ask_z(parent) -> str | None:
    box = QMessageBox(QMessageBox.Question, "Закрытие смены", ASK_Z,
                      QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, parent)
    box.button(QMessageBox.Yes).setText("ДА")
    box.button(QMessageBox.No).setText("НЕТ")
    box.button(QMessageBox.Cancel).setText("ОТМЕНА")
    return {QMessageBox.Yes: "yes", QMessageBox.No: "no"}.get(box.exec())


def edit_cash(parent, service, config: dict, journal) -> bool:
    return CashDialog(service, config, journal).exec() == QDialog.Accepted


def show_devices(parent, menu) -> None:
    from .devicesdialog import DevicesDialog         # окно тянет «Управление» (вопросы кассы) — не при импорте
    DevicesDialog(menu, parent).exec()


def edit_prices(parent, menu) -> None:
    PricesDialog(menu).exec()


def info(parent, text: str) -> None:
    QMessageBox.information(parent, "Смена", text)


def make_measure(parent, tank_cfg: dict, calc_l, base: bool, user: str, save):
    """Окно ручного замера (модально): записанный замер или None. Запись делает окно через `save`:
    сбой записи окно показывает само и остаётся открытым."""
    d = MeasureDialog(tank_cfg, calc_l, base, user=user, save=save)
    d.setParent(parent, d.windowFlags())
    d.exec()
    return d.result()


class ReportView(QWidget):
    """Просмотр сменного отчёта (для «Статистики смены»): листы A4, «Печать», «Назад». HTML строит `build_html`."""
    back = Signal()

    def __init__(self, build_html: Callable[[], str]):
        super().__init__()
        self.build_html = build_html
        self._html = ""
        self.preview = PagePreview()
        self.btn_print, self.btn_back = QPushButton("Печать"), QPushButton("Назад")
        row = QHBoxLayout()
        row.addWidget(self.btn_print)
        row.addStretch(1)
        row.addWidget(self.btn_back)
        lay = QVBoxLayout(self)
        lay.addWidget(self.preview, 1)
        lay.addLayout(row)
        self.btn_print.clicked.connect(lambda: pdf_out.print_html(self._html, self))
        self.btn_back.clicked.connect(self.back.emit)

    def html(self) -> str:
        return self._html

    def rebuild(self) -> None:
        self._html = self.build_html()
        self.preview.set_html(self._html)


class ShiftPage(QWidget):
    back = Signal()
    bg_done = Signal(str, object, object)       # (шаг, результат, ошибка) из рабочего потока
    kassa_done = Signal(str, object, object)    # (команда, результат, ошибка) из потока службы кассы
    COUNTER_COLS = ["ТРК", "Пистолет", "На начало\nсмены, л", "Прошло\nза смену, л", "На конец\nсмены, л", "Разница, л"]
    END_COL = 4
    DIFF_COL = 5
    COUNTER_NUM = (2, 3, 4, 5)                  # числовые колонки — вправо
    COUNTER_MID = (0, 1)                        # ТРК и пистолет — по центру
    SALES_COLS = ["Топливо", "Основание", "Литры", "Сумма, ₽"]
    SALES_NUM = (2, 3)

    ask_open = staticmethod(ask_open)           # (parent, session) -> вошёл ли выбранный
    ask_open_legacy = staticmethod(ask_open_legacy)     # без пользователей: (parent, ФИО, ИНН) -> (ФИО, ИНН) | None
    ask_z = staticmethod(ask_z)                 # (parent) -> "yes" | "no" | None (ОТМЕНА)
    edit_cash = staticmethod(edit_cash)         # (parent, служба смены, конфиг, журнал) -> записано ли
    edit_prices = staticmethod(edit_prices)     # (parent, главное меню): окно «Цены ГСМ»
    show_devices = staticmethod(show_devices)   # (parent, главное меню): окно «Обслуживание устройств»
    info = staticmethod(info)                   # (parent, текст)
    make_measure = staticmethod(make_measure)   # (parent, резервуар, расчётный остаток, базовый, ФИО, save) -> Measure | None

    def __init__(self, menu):
        super().__init__()
        self.menu = menu
        self.busy = False
        self.operation = ""                     # OP_OPEN / OP_CLOSE, пока идут шаги
        self._report_error: tuple[int, str] | None = None     # (смена, текст) — до успешного сохранения PDF на странице «Отчёты»
        self._step: dict = {}
        # ---- шапка: «Смена», строка о смене, тема ----
        self.title_label = QLabel("Смена")
        self.title_label.setFont(theme.px_font(20, bold=True))
        self.header = QLabel()                     # «Смена № 5 открыта 15.11.2026 18:30, старший смены …»
        self.header.setObjectName("shift")
        self.header.setFont(theme.px_font(14))
        self.theme_box = QComboBox()
        for key, title in theme.THEME_TITLES.items():
            self.theme_box.addItem(f"Тема: {title}", key)
        self.theme_box.setFont(theme.px_font(13))
        self.theme_box.setFocusPolicy(Qt.NoFocus)
        self.theme_box.activated.connect(lambda i: self.set_theme(self.theme_box.itemData(i)))
        top = QFrame()
        top.setObjectName("topbar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(theme.px(16), theme.px(6), theme.px(16), theme.px(6))
        tl.setSpacing(theme.px(16))
        tl.addWidget(self.title_label)
        tl.addWidget(self.header, 1)
        tl.addWidget(self.theme_box)
        self.msg_label = QLabel()
        self.msg_label.setWordWrap(True)
        bg, fg = theme.tok("yellow_msg")
        self.msg_label.setStyleSheet(f"background: {bg}; color: {fg}; padding: 4px;")
        self.msg_label.hide()
        self.busy_label = QLabel()
        self.busy_label.hide()

        # ---- «Отпущено через ТРК»: виды топлива слева, таблица по ТРК ----
        self.fuel_list = QListWidget()
        self.fuel_list.setObjectName("fuelList")
        self.fuel_list.setFixedWidth(theme.px(140))
        self.fuel_list.setFont(theme.px_font(15))
        self.fuel_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.fuel_list.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.fuel_list.currentTextChanged.connect(lambda _t: self._show_fuel())
        self.counters_table = self._table(self.COUNTER_COLS, self.COUNTER_NUM, self.COUNTER_MID)
        for c in self.COUNTER_MID:                    # ТРК и пистолет — узкие, цифрам — остальная ширина
            self.counters_table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.trk_caption = section_caption("Отпущено через ТРК")
        self._counters: list = []
        trk = self._card(self.trk_caption)
        tb = QHBoxLayout()
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(0)
        tb.addWidget(self.fuel_list)
        tb.addWidget(self.counters_table, 1)
        trk.layout().addLayout(tb, 1)

        # ---- «Реализация по рабочему месту» ----
        self.sales_table = self._table(self.SALES_COLS, self.SALES_NUM, fit=(0,))   # данные для проверки; не на экране
        self.sales_table.hide()
        self.real_box = QWidget()
        self.real_lay = QVBoxLayout(self.real_box)
        self.real_lay.setContentsMargins(theme.px(14), theme.px(6), theme.px(14), theme.px(8))
        self.real_lay.setSpacing(theme.px(2))
        real = self._card(section_caption("Реализация по рабочему месту"))
        real.layout().addWidget(self.real_box, 1)
        self.real_rows: dict[str, str] = {}        # подпись -> сумма (для тестов и доступности)

        # ---- кнопки ----
        self.btn_measure = QPushButton("Ручной замер топлива")
        self.btn_cash = QPushButton("Инкассация")
        self.btn_report = QPushButton("Сменный отчёт")   # на экране нет: сменный отчёт — первым в «Отчётах»
        self.btn_report.hide()
        self.btn_reports = QPushButton("Отчёты")
        self.btn_prices = QPushButton("Цены ГСМ")
        self.btn_devices = QPushButton("Устройства")
        self.btn_devices.setProperty("kind", "primary")
        self.btn_open = QPushButton("Открыть смену")
        self.btn_open.setProperty("kind", "open")
        self.btn_close = QPushButton("Закрыть смену")
        self.btn_close.setProperty("kind", "close")
        self.btn_back = QPushButton("Выход")
        self.status_label = QLabel()               # «Смена открыта» зелёным / «Смена закрыта» красным — текстом
        self.status_label.setFont(theme.px_font(16, bold=True))

        main = QWidget()
        main.setObjectName("shiftMain")
        lay = QVBoxLayout(main)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(top)
        body = QVBoxLayout()
        body.setContentsMargins(theme.px(12), theme.px(8), theme.px(12), theme.px(8))
        body.setSpacing(theme.px(8))
        body.addWidget(self.msg_label)
        body.addWidget(self.busy_label)
        upper = QHBoxLayout()                      # верх: ТРК 60 % | реализация 40 %
        upper.setSpacing(theme.px(8))
        upper.addWidget(trk, 6)
        upper.addWidget(real, 4)
        self.tanks_block = ShiftTanksBlock(self._tanks_of_shown, self.measure, self._tank_capacity, self._tank_views)
        body.addLayout(upper, 1)                   # верх и резервуары — ровно 50/50 по высоте
        body.addWidget(self.tanks_block, 1)
        lay.addLayout(body, 1)
        foot = QFrame()
        foot.setObjectName("statusbar")
        row = QHBoxLayout(foot)
        row.setContentsMargins(theme.px(12), theme.px(6), theme.px(12), theme.px(6))
        row.setSpacing(theme.px(14))
        for b in (self.btn_measure, self.btn_cash, self.btn_reports, self.btn_prices, self.btn_devices):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.status_label)
        row.addWidget(self.btn_open)
        row.addWidget(self.btn_close)
        row.addWidget(self.btn_back)
        for b in (self.btn_measure, self.btn_cash, self.btn_reports, self.btn_prices, self.btn_devices, self.btn_open,
                  self.btn_close, self.btn_back):
            b.setFont(theme.button_font(16))
            b.setMinimumHeight(max(theme.min_button(), theme.px(46)))
            b.setFocusPolicy(Qt.NoFocus)
        lay.addWidget(foot)
        self.reports_page = ReportsPage(self._ctx, lambda: self.menu.shift.sj.all(), self._shown,
                                        self._reports_dir, self._can_past, self._require_past, self._on_saved)
        self.inner = QStackedWidget()
        self.inner.addWidget(main)
        self.inner.addWidget(self.reports_page)
        self.main = main
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.inner)
        self.restyle()

        self.bg_done.connect(self._on_bg)
        self.kassa_done.connect(self._on_kassa)
        self.btn_back.clicked.connect(self.back.emit)
        self.btn_open.clicked.connect(self.open_shift)
        self.btn_close.clicked.connect(self.close_shift)
        self.btn_cash.clicked.connect(self.cash)
        self.btn_prices.clicked.connect(self.prices)
        self.btn_report.clicked.connect(lambda: self.show_report())
        self.btn_measure.clicked.connect(self._measure_selected)
        self.btn_devices.clicked.connect(self.devices)
        self.btn_reports.clicked.connect(self.show_reports)
        self.reports_page.back.connect(self.show_main)

    @staticmethod
    def _card(caption: QLabel) -> QFrame:
        """Карточка окна: шапка с заголовком (полоса surface-alt) и тело."""
        card = QFrame()
        card.setObjectName("shiftCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QFrame()
        head.setObjectName("shiftCardHead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(theme.px(12), theme.px(4), theme.px(12), theme.px(4))
        hl.addWidget(caption)
        hl.addStretch(1)
        lay.addWidget(head)
        return card

    def restyle(self) -> None:
        """Цвета окна по текущей теме (токены): карточки, шапка, кнопки смены, список видов топлива."""
        t = {k: theme.tok(k) for k in ("bg", "surface", "surface-alt", "border", "text", "text-muted", "accent",
                                       "ptitle-bg", "btn-primary", "btn-primary-br", "btn-primary-text",
                                       "btn-danger-br", "btn_dis_bg", "btn_dis_text", "btn-neutral", "btn-hover",
                                       "trk-selected-text")}
        r = theme.px(10)
        self.setStyleSheet(theme.build_qss() + f"""
QWidget#shiftMain {{ background: {t['bg']}; }}
QFrame#topbar, QFrame#statusbar {{ background: {t['surface']}; border: none; }}
QFrame#topbar {{ border-bottom: 1px solid {t['border']}; }}
QFrame#statusbar {{ border-top: 1px solid {t['border']}; }}
QLabel#shift {{ color: {t['text-muted']}; }}
QFrame#shiftCard {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: {r}px; }}
QFrame#shiftCardHead {{ background: {t['surface-alt']}; border: none; border-bottom: 1px solid {t['border']};
    border-top-left-radius: {r}px; border-top-right-radius: {r}px; }}
QListWidget#fuelList {{ background: {t['surface']}; border: none; border-right: 1px solid {t['border']}; }}
QListWidget#fuelList::item {{ padding: {theme.px(7)}px {theme.px(10)}px; border-bottom: 1px solid {t['border']}; }}
QListWidget#fuelList::item:selected {{ background: {t['accent']}; color: {t['trk-selected-text']}; }}
QFrame#shiftCard QTableWidget {{ background: {t['surface']}; border: none; gridline-color: {t['border']}; }}
QFrame#shiftCard QHeaderView::section {{ background: {t['surface-alt']}; color: {t['text-muted']}; border: none;
    border-bottom: 1px solid {t['border']}; padding: 2px 8px; }}
QFrame#statusbar QPushButton {{ padding: 6px 16px; background: {t['btn-neutral']}; color: {t['text']};
    border: 1px solid {t['border']}; border-radius: {theme.px(8)}px; }}
QFrame#statusbar QPushButton:hover {{ background: {t['btn-hover']}; }}
QFrame#statusbar QPushButton[kind="primary"] {{ background: {t['btn-primary']}; border-color: {t['btn-primary-br']};
    color: {t['btn-primary-text']}; }}
QFrame#statusbar QPushButton[kind="close"] {{ background: {t['btn-danger-br']}; border-color: {t['btn-danger-br']};
    color: {t['trk-selected-text']}; }}
QFrame#statusbar QPushButton[kind="open"] {{ background: {t['accent']}; border-color: {t['accent']};
    color: {t['trk-selected-text']}; }}
QFrame#statusbar QPushButton:disabled {{ background: {t['btn_dis_bg']}; color: {t['btn_dis_text']};
    border-color: {t['border']}; }}
""")
        i = self.theme_box.findData(theme.theme_name())
        if i >= 0:
            self.theme_box.setCurrentIndex(i)

    @staticmethod
    def _table(cols: list[str], num: tuple[int, ...] = (), mid: tuple[int, ...] = (),
               fit: tuple[int, ...] = ()) -> QTableWidget:
        """Таблица без номеров строк: колонки делят ширину поровну, `fit` — по содержимому (длинный текст
        не обрезается); числа — вправо (и заголовок над ними), `mid` — по центру."""
        t = QTableWidget(0, len(cols))
        t.setHorizontalHeaderLabels(cols)
        t.setFont(theme.num_font(15))
        t.horizontalHeader().setFont(theme.px_font(13, bold=True))
        t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)       # окно «Смена» — без прокруток
        t.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        t.setShowGrid(False)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.verticalHeader().hide()
        h = t.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.Stretch)
        for c in range(len(cols)):
            if c in fit:
                h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
            t.horizontalHeaderItem(c).setTextAlignment(_align(c, num, mid))
        return t

    @property
    def _session(self):
        return getattr(self.menu, "session", None)

    def _can_past(self) -> bool:
        s = self._session
        return s is None or s.can("past_reports")

    def _require_past(self) -> bool:
        return allowed(self._session, "past_reports", "Смена")

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key_Escape:
            if self.busy:                       # идут шаги открытия/закрытия — с окна не уйти
                return
            if self.inner.currentWidget() is self.reports_page:
                self.show_main()
            else:
                self.back.emit()
            return
        super().keyPressEvent(e)

    # ---------- вид ----------

    def _shown(self) -> Shift | None:
        sj = self.menu.shift.sj
        return sj.current() or sj.last_closed()

    def refresh(self) -> None:
        svc = self.menu.shift
        cur, shown = svc.current(), self._shown()
        if cur is not None:
            self.header.setText(f"Смена № {cur.number} открыта {_dt(cur.opened_at)}, старший смены {cur.opened_by}")
        elif shown is not None:
            self.header.setText(f"Смена закрыта (последняя № {shown.number} закрыта {_dt(shown.closed_at)})")
        else:
            self.header.setText("Смена закрыта")
        for b in (self.btn_cash, self.btn_report, self.btn_reports, self.btn_prices, self.btn_open, self.btn_close,
                  self.btn_back, self.btn_devices):
            b.setEnabled(not self.busy)
        self.btn_open.setEnabled(not self.busy and cur is None)
        self.btn_close.setEnabled(not self.busy and cur is not None)
        # одна кнопка смены: открыта — «Смена открыта» зелёным и красная «Закрыть смену»; закрыта — наоборот
        self.btn_open.setVisible(cur is None)
        self.btn_close.setVisible(cur is not None)
        self.status_label.setText("Смена открыта" if cur is not None else "Смена закрыта")
        self.status_label.setStyleSheet(f"color:{theme.tok('ok_green') if cur is not None else theme.tok('red_text')};")
        self.btn_report.setEnabled(not self.busy and shown is not None)
        self.btn_reports.setEnabled(not self.busy and shown is not None)
        s = self._session
        if s is not None and not s.can("prices"):
            self.btn_prices.setEnabled(False)
        self.btn_prices.setToolTip(deny_text("prices") if s is not None and not s.can("prices") else "")
        self._fill_tables(shown)
        self._fill_tanks(shown)
        self.update_messages()

    def update_messages(self) -> None:
        cur = self.menu.shift.current()
        lines = []
        if cur is not None and cur.kassa_note:
            lines.append(kassa_note_text(cur.kassa_note))
        if self._report_error is not None:
            lines.append(self._report_error[1])
        self.msg_label.setText("\n".join(lines))
        self.msg_label.setVisible(bool(lines))

    def _report(self, shift: Shift):
        svc = self.menu.shift
        return shift_report(svc.sj, self.menu.journal, runtime(self.menu.config), shift, svc.clock_now())

    def _fill_tables(self, shift: Shift | None) -> None:
        if shift is None:
            self._counters = []
            self.fuel_list.clear()
            self.counters_table.setRowCount(0)
            self.sales_table.setRowCount(0)
            self._fill_real(None, None)
            return
        r = self._report(shift)
        self._counters = list(r.counters)
        self._open = shift.is_open
        keep = self.fuel_list.currentItem().text() if self.fuel_list.currentItem() else None
        fuels = list(dict.fromkeys(c.fuel for c in r.counters))
        if [self.fuel_list.item(i).text() for i in range(self.fuel_list.count())] != fuels:
            self.fuel_list.blockSignals(True)
            self.fuel_list.clear()
            self.fuel_list.addItems(fuels)
            self.fuel_list.blockSignals(False)
        row = fuels.index(keep) if keep in fuels else 0
        if fuels:
            self.fuel_list.setCurrentRow(row)
        self._show_fuel()
        rows = [(fuel, basis, fmt_liters(v), fmt_money(a)) for (fuel, basis), (v, a, _d) in sorted(r.sales.items())]
        rows += [("Итого наличные", "", "", fmt_money(r.cash_total)),
                 ("Итого безналичные", "", "", fmt_money(r.cashless_total)),
                 ("Технологический отпуск", "", fmt_liters(r.tech_liters), "")]
        self.sales_table.setRowCount(len(rows))
        for i, vals in enumerate(rows):
            for col, v in enumerate(vals):
                item = QTableWidgetItem(str(v))
                item.setTextAlignment(_align(col, self.SALES_NUM))
                self.sales_table.setItem(i, col, item)
        self._fill_real(shift, r)

    def _show_fuel(self) -> None:
        """Таблица «Отпущено через ТРК» по выбранному виду топлива. Счётчик не считан — «—» в начале/конце/разнице,
        «Прошло за смену» — как обычно. В открытой смене «На конец» — расчётно (начало + прошло), разницы ещё нет."""
        item = self.fuel_list.currentItem()
        fuel = item.text() if item is not None else ""
        self.trk_caption.setText(f"Отпущено через ТРК: {fuel}" if fuel else "Отпущено через ТРК")
        rows = [c for c in self._counters if c.fuel == fuel]
        is_open = getattr(self, "_open", False)
        red = QColor(theme.tok("red_text"))

        def num(x):
            return fmt_liters(x) if x is not None else "—"

        self.counters_table.setRowCount(len(rows) + 1)
        total = Decimal(0)
        for i, c in enumerate(rows):
            total += c.by_program
            if is_open:
                end = c.start + c.by_program if c.start is not None else None
                diff = None
            else:
                end, diff = c.end, c.diff
                if c.start is None or c.end is None:
                    end = diff = None
            vals = [c.pump, c.nozzle, num(c.start), fmt_liters(c.by_program), num(end), num(diff)]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                it.setTextAlignment(_align(col, self.COUNTER_NUM, self.COUNTER_MID))
                if col == self.DIFF_COL and diff is not None and (c.bad or diff < 0):
                    it.setForeground(red)
                    it.setFont(theme.num_font(15, bold=True))
                self.counters_table.setItem(i, col, it)
        last = len(rows)
        for col, v in enumerate(["Итого", "", "", fmt_liters(total), "", ""]):
            it = QTableWidgetItem(v)
            it.setTextAlignment(_align(col, self.COUNTER_NUM) if col else Qt.AlignLeft | Qt.AlignVCenter)
            it.setFont(theme.num_font(15, bold=True))
            it.setBackground(QColor(theme.tok("ptitle-bg")))
            self.counters_table.setItem(last, col, it)

    def _fill_real(self, shift: Shift | None, r) -> None:
        """«Реализация по рабочему месту»: по видам топлива (литры и сумма), технологический отпуск, товары
        магазина, наличные, инкассация и остаток наличных, безналичные и жирное «Итого» (выручка)."""
        while self.real_lay.count():
            it = self.real_lay.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()
        self.real_rows = {}
        if shift is None or r is None:
            return
        by_fuel: dict[str, list[Decimal]] = {}
        for (fuel, _basis), (v, a, _d) in r.sales.items():
            acc = by_fuel.setdefault(fuel, [Decimal(0), Decimal(0)])
            acc[0] += v
            acc[1] += a
        mv = self.menu.shift.sj.cash(shift.id)
        collected = (mv.to_bank + mv.to_office) if mv is not None else Decimal(0)
        cfg = runtime(self.menu.config)
        now = (shift.closed_at or self.menu.shift.clock_now().isoformat(timespec="seconds"))
        try:
            summary = r.cash or cash_summary(cfg, fills_of(self.menu.journal, shift, now),
                                             prev_to_next(self.menu.shift.sj, cfg, self.menu.journal), mv)
            rest = summary.to_next
        except Exception:  # noqa: BLE001 — нет данных движения: остаток не показываем
            rest = None
        self._real_head("По видам топлива")
        for fuel, (v, a) in sorted(by_fuel.items()):
            self._real_row(fuel, f"{fmt_money(a)} ₽", f"{fmt_liters(v)} л")
        if r.tech_liters:
            self._real_row("Технологический отпуск", "—", f"{fmt_liters(r.tech_liters)} л")
        self._real_head("Товары магазина")
        self._real_row("0 позиций", "0,00 ₽")
        self.real_lay.addStretch(1)
        self._real_sum("Наличные", f"{fmt_money(r.cash_total)} ₽")
        self._real_sum("Инкассация", f"−{fmt_money(collected)} ₽" if collected else "0,00 ₽", sub=True)
        self._real_sum("Остаток наличных", f"{fmt_money(rest)} ₽" if rest is not None else "—", sub=True)
        self._real_sum("Безналичные", f"{fmt_money(r.cashless_total)} ₽")
        self._real_sum("Итого", f"{fmt_money(r.cash_total + r.cashless_total)} ₽", total=True)

    def _real_head(self, text: str) -> None:
        lb = QLabel(text.upper())
        lb.setFont(theme.px_font(12))
        lb.setStyleSheet(f"color:{theme.tok('text-muted')};")
        self.real_lay.addWidget(lb)

    def _real_row(self, name: str, value: str, liters: str = "") -> None:
        w = QFrame()
        w.setObjectName("realRow")
        w.setStyleSheet(f"QFrame#realRow{{border:none;border-bottom:1px solid {theme.tok('border')};}}")
        h = QHBoxLayout(w)
        h.setContentsMargins(theme.px(2), theme.px(2), theme.px(2), theme.px(2))
        a = QLabel(name)
        a.setFont(theme.px_font(15))
        h.addWidget(a)
        if liters:
            lt = QLabel(liters)
            lt.setFont(theme.num_font(13))
            lt.setStyleSheet(f"color:{theme.tok('text-muted')};")
            h.addWidget(lt)
        h.addStretch(1)
        b = QLabel(value)
        b.setFont(theme.num_font(15, bold=True))
        h.addWidget(b)
        self.real_rows[name] = value
        self.real_lay.addWidget(w)

    def _real_sum(self, name: str, value: str, sub: bool = False, total: bool = False) -> None:
        w = QFrame()
        w.setObjectName("realSum")
        bg = theme.tok("ptitle-bg") if total else ("transparent" if sub else theme.tok("surface-alt"))
        w.setStyleSheet(f"QFrame#realSum{{background:{bg};border-radius:{theme.px(8)}px;}}")
        h = QHBoxLayout(w)
        h.setContentsMargins(theme.px(12), theme.px(3), theme.px(12), theme.px(3))
        size = 16 if total else (13 if sub else 15)
        a, b = QLabel(name), QLabel(value)
        a.setFont(theme.px_font(size, bold=not sub))
        b.setFont(theme.num_font(size, bold=not sub))
        if sub:
            for lb in (a, b):
                lb.setStyleSheet(f"color:{theme.tok('text-muted')};")
        h.addWidget(a)
        h.addStretch(1)
        h.addWidget(b)
        self.real_rows[name] = value
        self.real_lay.addWidget(w)

    # ---------- резервуарный парк ----------

    def _tanks_of_shown(self):
        """Резервуары за показанную смену: от открытия до закрытия (у открытой — до сейчас)."""
        shown = self._shown()
        if shown is None:
            return []
        svc, config = self.menu.shift, runtime(self.menu.config)
        end = datetime.fromisoformat(shown.closed_at) if shown.closed_at else svc.clock_now()
        tech = {b.name for b in load_bases(config) if b.tech}
        return shift_tanks(config, self.menu.journal, self.menu.tank_journal, tech,
                           datetime.fromisoformat(shown.opened_at), end)

    def _tank_capacity(self, number: int) -> Decimal | None:
        """Ёмкость резервуара из конфига, л (для доли на кнопке); нет или ноль — None."""
        cfg = next((t for t in runtime(self.menu.config).get("tanks") or [] if int(t["number"]) == number), None)
        cap = cfg.get("capacity") if cfg is not None else None
        return Decimal(str(cap)) if cap else None

    def _tank_views(self):
        """Карточки резервуаров — те же данные, что у полосы «Управления» (уровнемеры или расчёт)."""
        cfg = runtime(self.menu.config)
        limit = int(ws_settings(cfg)["fill_limit"])
        gauges = getattr(self.menu, "gauges", None)
        if gauges is not None:
            tj = getattr(self.menu, "tank_journal", None)
            blocked = tj.blocked() if tj is not None else set()
            return views_from_readings(cfg, gauges.readings(), gauges.alarms(), blocked, limit)
        tech = {b.name for b in load_bases(cfg) if b.tech}
        return tank_views(cfg, self.menu.journal, tech, limit)

    def _fill_tanks(self, shown: Shift | None) -> None:
        block = self.tanks_block
        block.setVisible(bool(runtime(self.menu.config).get("tanks")))
        block.update_view()
        on = shown is not None and shown.is_open and not self.busy
        block.set_measure_enabled(on)
        self.btn_measure.setEnabled(block.measure_allowed())
        self.btn_measure.setToolTip("" if on else "Ручной замер — только в открытой смене")

    def _measure_selected(self) -> None:
        """«Ручной замер топлива»: окно замера для резервуара, выбранного карточкой."""
        n = self.tanks_block.selected()
        if n is not None and self.tanks_block.measure_allowed():
            self.measure(n)

    def set_theme(self, name: str) -> None:
        """Тема из шапки «Смены»: всё приложение на лету, выбор запоминается (как плитка «Ещё» в «Управлении»)."""
        if not name or name == theme.theme_name():
            return
        ws = getattr(self.menu, "workstation", None)
        if ws is not None:
            ws.set_look(name, theme.is_large())         # «Управление» перекрашивается и сохраняет выбор
        else:
            theme.apply_theme(QApplication.instance(), name, theme.is_large())
            save_prefs({"theme": name, "large": theme.is_large()}, PREFS_PATH)
        relook = getattr(self.menu, "relook", None)
        if callable(relook):
            relook()
        self.restyle()
        self.refresh()

    def devices(self) -> None:
        """«Устройства»: обслуживание устройств — касса (смена ККТ, X/Z, внесение, чеки), платёжный терминал."""
        type(self).show_devices(self, self.menu)

    def measure(self, tank: int) -> None:
        """«Внести ручной замер» выбранного резервуара открытой смены: окно, запись в журнал, внеочередной пересчёт."""
        shown = self._shown()
        if self.busy or shown is None or not shown.is_open:
            return
        config = runtime(self.menu.config)
        cfg = next((t for t in config.get("tanks") or [] if int(t["number"]) == tank), None)
        if cfg is None:
            return
        r = self.menu.gauges.readings().get(tank)
        calc_l = r.volume_l if r is not None and r.ok else None
        s = self._session
        m = type(self).make_measure(self, cfg, calc_l, tank not in non_math_tanks(config),
                                    s.full_name if s is not None else "", self.menu.tank_journal.add_measure)
        if m is None:
            return
        self.menu.gauges.refresh()
        self.tanks_block.update_view()

    # ---------- отчёты ----------

    def _ctx(self) -> Ctx:
        s = self._session
        return Ctx(self.menu.journal, self.menu.shift.sj, runtime(self.menu.config), self.menu.shift.clock_now(),
                   self.menu.config.get("station", "АЗС"), s.full_name if s is not None else "")

    def _reports_dir(self) -> Path:
        return reports_dir(self.menu.config, self.menu.config_path)

    def _on_saved(self, key: str, period: Period, path: Path) -> None:
        """PDF сменного отчёта закрытой смены, сохранённый вручную: путь — в базу, «не сохранён» снимается."""
        if key != "shift" or path.suffix.lower() != ".pdf":
            return
        shift = self.menu.shift.sj.get(period.last.id)
        if shift.is_open:
            return
        self.menu.shift.sj.set_report(shift.id, str(path))
        if self._report_error is not None and self._report_error[0] == shift.id:
            self._report_error = None
            self.update_messages()

    def show_report(self, shift: Shift | None = None) -> None:
        """Страница «Отчёты» на сменном отчёте смены `shift` (нет — показанной)."""
        shift = shift or self._shown()
        if shift is None:
            return
        self.reports_page.open_report("shift", shift)
        self.inner.setCurrentWidget(self.reports_page)

    def show_reports(self) -> None:
        """«Отчёты»: последний выбранный отчёт (сначала — «Детальный по продажам ГСМ») по своей смене."""
        shift = self._shown()
        if shift is None:
            return
        self.reports_page.open_report(self.reports_page.picked, shift)
        self.inner.setCurrentWidget(self.reports_page)

    def show_main(self) -> None:
        self.inner.setCurrentWidget(self.main)
        self.refresh()

    # ---------- движение наличных ----------

    def cash(self) -> None:
        type(self).edit_cash(self, self.menu.shift, runtime(self.menu.config), self.menu.journal)
        self.refresh()

    # ---------- цены ГСМ ----------

    def prices(self) -> None:
        if not allowed(self._session, "prices", "Смена"):
            return
        type(self).edit_prices(self, self.menu)
        self.refresh()

    # ---------- шаги в фоне ----------

    def _begin(self, text: str, operation: str) -> None:
        self.busy, self.operation = True, operation
        self.busy_label.setText(text)
        self.refresh()

    def _end(self) -> None:
        self.busy, self.operation = False, ""
        self.busy_label.clear()
        self.menu.set_closing(False)
        self.refresh()

    def _bg(self, step: str, fn) -> None:
        def work():
            res, err = None, None
            try:
                res = fn()
            except Exception as e:  # noqa: BLE001 — ошибка шага показывается оператору
                err = e
            self.bg_done.emit(step, res, err)

        threading.Thread(target=work, name=f"shift-{step}", daemon=True).start()

    def _kassa(self, name: str, fn) -> None:
        self.menu.kassa.submit(name, fn, done=lambda res, err: self.kassa_done.emit(name, res, err))

    def _on_bg(self, step: str, res, err) -> None:
        if err is not None:
            if step == "end":
                self._abort(str(err))
            else:
                self._end()
                type(self).info(self, str(err))
            return
        if step == "open":
            shift, no_data = res
            self._step.update(shift=shift, no_data=no_data)
            kassa = self.menu.kassa
            st = kassa.last_status if kassa is not None else None
            if kassa is not None and not (st is not None and st.shift_open):
                by, inn = self._step["who"]

                def open_kkt(k):
                    return None if k.status().shift_open else k.open_shift(by, inn)

                self._kassa("open_shift", open_kkt)
                return
            self._opened("")
        elif step == "end":
            self._after_end()

    def _on_kassa(self, name: str, res, err) -> None:
        if name == "z_check":
            if err is None and res is False:        # смены на кассе нет — Z снимать нечего, вопроса нет
                self._close(False, None, NO_Z)
            else:                                   # смена открыта или касса не ответила — вопрос, как всегда
                self._ask_z()
        elif name == "open_shift":
            note = err.text if err is not None else ""
            if note:
                self.menu.shift.sj.set_kassa_note(self._step["shift"].id, note)
            self._opened(note)
        elif name == "close_shift":
            if err is not None:
                self._abort(Z_FAILED.format(text=err.text))
                return
            self._close(True, res.shift if res is not None else None)

    # ---------- открытие (раздел 5) ----------

    def open_shift(self) -> None:
        svc = self.menu.shift
        if self.busy or svc.is_open:
            return
        s = self._session
        if s is None:                           # старый режим: кассир из настроек рабочего места
            wsc = ws_settings(self.menu.config)
            ans = type(self).ask_open_legacy(self, str(wsc.get("cashier") or ""), str(wsc.get("cashier_inn") or ""))
            if ans is None:
                return
            by, inn = ans
        elif s.user is None:                    # никто не вошёл — смену не открыть
            return
        else:
            entered = s.user.id
            ok = type(self).ask_open(self, s)
            if s.user is None or s.user.id != entered:
                self.menu.update_access()       # выбранный в окне стал вошедшим — доступ меню по его правам
            if not ok:
                return
            by, inn = s.full_name, s.inn
        station = self.menu.station
        self._step = {"who": (by, inn)}
        self._begin(READING, OP_OPEN)
        self._bg("open", lambda: svc.open(station, by, inn))

    def _opened(self, note: str) -> None:
        self._end()
        parts = [OPENED, *self._step.get("no_data", [])]
        if note:
            parts.append(kassa_note_text(note))
        type(self).info(self, "\n\n".join(parts))

    # ---------- закрытие (раздел 6) ----------

    def _blockers(self, cfg: dict) -> list[str]:
        ops = self.menu._apply_blockers()
        unprinted = len(ReceiptJournal(self.menu.journal).unfinished())
        return self.menu.shift.close_blockers(ops, unprinted, cfg)

    def close_shift(self) -> None:
        svc = self.menu.shift
        if self.busy or not svc.is_open:
            return
        cfg = shift_settings(self.menu.config)
        blockers = self._blockers({**cfg, "cash_required": False})      # операции и чеки — до окна денег
        if blockers:
            type(self).info(self, "\n".join(blockers))
            return
        if not type(self).edit_cash(self, svc, runtime(self.menu.config), self.menu.journal):
            self.refresh()                      # ОТМЕНА в окне денег — закрытие прервано
            if cfg["cash_required"] and svc.sj.cash(svc.current().id) is None:
                type(self).info(self, NO_CASH_TEXT)
            return
        blockers = self._blockers(cfg)          # за время окна могли начаться операции; движение денег записано?
        if blockers:
            self.refresh()
            type(self).info(self, "\n".join(blockers))
            return
        station = self.menu.station
        self._step = {}
        self.menu.set_closing(True)             # «Управление» недоступно до конца закрытия
        self._begin(READING, OP_CLOSE)
        self._bg("end", lambda: svc.read_end(station))

    def _after_end(self) -> None:
        if self.menu.kassa is None:
            self._close(False, None)
            return
        self._kassa("z_check", lambda k: k.status().shift_open)     # открыта ли смена на кассе — спросить её саму

    def _abort(self, text: str = "") -> None:
        """Закрытие прервано после чтения суммарников на конец: они стираются, смена остаётся открытой."""
        self.menu.shift.cancel_end()
        self._end()
        if text:
            type(self).info(self, text)

    def _ask_z(self) -> None:
        ans = type(self).ask_z(self)
        if ans is None:
            self._abort()
            return
        if ans == "no":
            self._close(False, None)
            return
        by, inn = self.menu.shift.cashier()
        self._kassa("close_shift", lambda k: k.close_shift(by, inn))

    def _close(self, z_done: bool, z_shift: int | None, note: str = "") -> None:
        try:
            shift = self.menu.shift.close(z_done, z_shift)
        except ValueError as e:
            self._abort(str(e))
            return
        self.menu.backup_now("закрытие смены")      # копия базы и настроек — сбой копии смену не держит
        error = ""
        try:                                    # автосохранение: PDF сменного отчёта в папку отчётов, путь — в базу
            ctx = self._ctx()
            doc = shift_doc(shift_report(ctx.sj, ctx.journal, ctx.config, shift, ctx.now), ctx.station, ctx.by,
                            ctx.now, ctx.config)
            path = self._reports_dir() / f"{doc.file_stem}.pdf"
            pdf_out.save_pdf(to_html(doc), path, is_wide(doc))
            self.menu.shift.sj.set_report(shift.id, str(path))
        except Exception as e:  # noqa: BLE001 — любой сбой автосохранения не должен оставлять окно занятым
            error = REPORT_NOT_SAVED.format(text=e)
            self._report_error = (shift.id, error)
        self._end()
        self.show_report(self.menu.shift.sj.get(shift.id))
        text = "\n\n".join(t for t in (note, error) if t)
        if text:
            type(self).info(self, text)
