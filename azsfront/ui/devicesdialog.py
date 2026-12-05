"""«Устройства» окна «Смена» — обслуживание устройств: касса (смена ККТ, X/Z, внесение/выплата, чеки), терминал.

Касса — та же страница, что «Управление → Ещё → Чеки» (`KassaPage`). Платёжного терминала в программе пока нет —
вкладка говорит об этом. Настройка оборудования — кнопкой «Настройки устройств…» («Параметры системы → Устройства»).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QTabWidget, QVBoxLayout, QWidget

from ..bases import ws_settings
from . import theme
from .kassapage import KassaPage
from .workstation import ask_amount, ask_yes

TITLE = "Обслуживание устройств"
NO_TERMINAL = "Платёжный терминал в программе пока не подключён."


def cashier_of(menu) -> tuple[str, str]:
    """Кассир команд кассы: старший открытой смены, без смены — вошедший, иначе — из настроек рабочего места."""
    who = menu.shift.cashier() if getattr(menu, "shift", None) is not None else None
    session = getattr(menu, "session", None)
    if who is None and session is not None:
        who = (session.full_name, session.inn)
    if who is None:
        s = ws_settings(menu.config)
        who = (s["cashier"], s["cashier_inn"])
    return who


class DevicesDialog(QDialog):
    def __init__(self, menu, parent=None):
        super().__init__(parent)
        self.menu = menu
        self.setWindowTitle(TITLE)
        ws = getattr(menu, "workstation", None)
        receipts = ws.receipts if ws is not None else None       # чеки после налива ведёт «Управление»
        cashier, inn = cashier_of(menu)
        self.kassa_page = KassaPage(menu.kassa, receipts, cashier, inn,
                                    ask_yes=lambda text: ask_yes(self, text),
                                    ask_amount=lambda text: ask_amount(self, text))
        self.terminal_page = QWidget()
        tl = QVBoxLayout(self.terminal_page)
        lb = QLabel(NO_TERMINAL)
        lb.setAlignment(Qt.AlignCenter)
        lb.setFont(theme.px_font(16))
        tl.addWidget(lb)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.kassa_page, "Касса")
        self.tabs.addTab(self.terminal_page, "Платёжный терминал")
        self.btn_settings = QPushButton("Настройки устройств…")
        self.btn_close = QPushButton("Закрыть")
        for b in (self.btn_settings, self.btn_close):
            b.setMinimumSize(theme.px(150), theme.px(46))
        bottom = QHBoxLayout()
        bottom.addWidget(self.btn_settings)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_close)
        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs, 1)
        lay.addLayout(bottom)
        self.btn_settings.clicked.connect(self.open_settings)
        self.btn_close.clicked.connect(self.accept)
        self.resize(theme.px(1000), theme.px(620))

    def open_settings(self) -> None:
        opener = getattr(self.menu, "open_settings", None)
        if callable(opener):
            opener(page="devices")
