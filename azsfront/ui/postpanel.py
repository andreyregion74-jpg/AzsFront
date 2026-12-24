"""Панель поста: оформление заказа, последняя продажа, операции по посту. Недоступное — серое, не скрытое."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout)

from ..bases import cashless_names
from ..controller import SHIFT_CLOSED_TEXT, Journal, Station
from ..protocols.common import State
from .moretiles import MoreTiles
from .orderlogic import reorder_from
from .postmodel import PostColor, PostView, fmt_liters, fmt_money, underfill_refund
from .sidebar import SIDEBAR_MAIN, SIDEBAR_MORE, mark_not_ready
from .theme import base_font, button_font, min_button, px, px_font

REPORTS_MORE = [n for n in SIDEBAR_MAIN if n != "Продажи"] + SIDEBAR_MORE
CANCEL_TEXT = "Отменить заказ"
CANCEL_TIP = ("Снять заказ с поста; идёт налив — с остановом колонки. "
              "Налитое всегда записывается в журнал по факту")
MOVE_SENT_TIP = "Доза уже на колонке — сначала «Отменить заказ»"
EMERGENCY_TEXT = "Аварийный сброс заказа"
EMERGENCY_TIP = ("Нет связи с колонкой: налитое вводится с дисплея ТРК, заказ снимается, "
                 "пост блокируется до проверки")


def set_kind(b: QPushButton, kind: str) -> None:
    """Вид кнопки по макету: "primary" (бледно-синяя главная), "danger" (красная контурная), "" — нейтральная."""
    if b.property("kind") == kind:
        return
    b.setProperty("kind", kind)
    b.style().unpolish(b)
    b.style().polish(b)


def _button(text: str, kind: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setProperty("kind", kind)
    b.setFont(button_font())
    b.setMinimumHeight(min_button())
    return b


class PostPanel(QFrame):
    operation = Signal(str)          # start | stop | cancel_order | resume | stop_all | start_all | off
    nozzle_changed = Signal()        # имитатор: кран снят / повешен — обновить экран
    order_requested = Signal(int)    # «Заказ ГСМ»: окно заказа с выбором основания
    page_requested = Signal(str)     # «Продажи» и пункты плитки «Ещё»: страница второго окна
    look_requested = Signal(str, bool)    # плитка «Ещё»: тема, крупный шрифт

    def __init__(self, station: Station, journal: Journal):
        super().__init__()
        self.station, self.journal = station, journal
        self.pump = 0
        self.bases: list = []                   # основания оплаты (Workstation): вид — наличные или безнал
        self._last_pump: int | None = None      # для какой ТРК показана последняя продажа
        self._last_stale = True
        self.setObjectName("ops")                       # правая колонка — карточка (макет)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(px(12), px(12), px(12), px(12))
        lay.setSpacing(px(8))
        self.header = QLabel()
        self.header.setObjectName("ptitle")
        self.header.setMinimumWidth(1)                  # длинный заголовок не раздвигает панель и окно
        self.header.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.header)

        self.btn_order = _button("Заказ ГСМ", "primary")
        self.btn_settle = _button("Расчёт")             # вместо «Заказ ГСМ» на посту, ждущем оплаты постоплаты
        self.btn_reorder = _button("Повторить заказ")
        self.last_row: dict | None = None               # последняя строка журнала поста (refresh_last)
        self.btn_goods = _button("Товары магазина")
        self.btn_receipt = _button("Чек")               # за прошлый налив (основание с «Без чека»)
        self.btn_receipt.setToolTip("Enter — напечатать чек за прошлый налив")
        self.btn_no_receipt = _button("Без чека")
        self.order_box = order_box = QGroupBox("Заказ")
        ol = QHBoxLayout(order_box)
        for b in (self.btn_receipt, self.btn_no_receipt, self.btn_settle, self.btn_order, self.btn_goods):
            ol.addWidget(b)
        self.btn_reorder.setParent(self)                # на экране кнопки нет (решение пользователя); логика — для клавиш
        self.btn_reorder.hide()
        self.btn_receipt.hide()
        self.btn_no_receipt.hide()
        self.btn_settle.hide()
        lay.addWidget(order_box)
        self.btn_order.clicked.connect(lambda: self.order_requested.emit(self.pump))

        self.last_box = last_box = QGroupBox("Последняя продажа")
        ll = QVBoxLayout(last_box)
        self.last = QLabel()
        self.last.setWordWrap(True)
        ll.addWidget(self.last)
        lay.addWidget(last_box)

        self.btn_start = _button("Пуск")
        self.btn_move = _button("Перенос")
        self.btn_stop = _button("Стоп", "danger")
        self.btn_cancel_order = _button(CANCEL_TEXT)
        self.btn_cancel_order.setToolTip(CANCEL_TIP)
        self.btn_resume = _button("Долив")
        self.btn_off = _button("Отключить")
        self.ops_box = QGroupBox("Операции ТРК")
        grid = QGridLayout(self.ops_box)
        for i, b in enumerate((self.btn_start, self.btn_stop, self.btn_cancel_order,     # по три в два ряда
                               self.btn_resume, self.btn_move, self.btn_off)):
            grid.addWidget(b, i // 3, i % 3)
        lay.addWidget(self.ops_box)

        self.btn_stop_all = _button("Стоп все", "danger")
        self.btn_start_all = _button("Старт все", "primary")
        self.all_box = all_box = QGroupBox("Все ТРК")
        al = QGridLayout(all_box)
        al.addWidget(self.btn_stop_all, 0, 0)
        al.addWidget(self.btn_start_all, 0, 1)
        lay.addWidget(all_box)

        # Демо-режим: кран на имитаторе снимает/вешает техник — малыми кнопками в «Дополнительно» (группа «Все ТРК»
        # по макету — только «Стоп все» / «Старт все»; окно 1280×720 без прокрутки). На настоящих линиях кнопок нет.
        self.btn_lift: QPushButton | None = None
        self.btn_hang: QPushButton | None = None
        if any(line.emulator is not None for line in station.lines):
            self.btn_lift = _button("Снять кран")
            self.btn_hang = _button("Повесить кран")
            self.btn_lift.setToolTip("Ctrl+↑ — снять кран на имитаторе")
            self.btn_hang.setToolTip("Ctrl+↓ — повесить кран на имитаторе")
            self.btn_lift.clicked.connect(lambda: self.emu_nozzle(up=True))
            self.btn_hang.clicked.connect(lambda: self.emu_nozzle(up=False))

        self.btn_sales = _button("Продажи")
        self.btn_more = _button("Ещё")
        self.btn_more.setCheckable(True)
        self.more_open = False
        self.tiles = MoreTiles(REPORTS_MORE)
        self.tiles.hide()
        self.items: dict[str, QPushButton] = {"Продажи": self.btn_sales, **self.tiles.items}
        for name, b in self.tiles.items.items():
            mark_not_ready(b, name)
        self.tiles.item_chosen.connect(self._item_chosen)
        self.tiles.look_changed.connect(self.look_requested)
        self.btn_sales.clicked.connect(lambda: self.page_requested.emit("Продажи"))
        self.btn_more.clicked.connect(lambda: self.set_more_open(not self.more_open))
        self.extra_box = QGroupBox("Дополнительно")
        rl = QHBoxLayout(self.extra_box)
        rl.addWidget(self.btn_sales)
        rl.addWidget(self.btn_more)
        if self.btn_lift is not None:
            rl.addWidget(self.btn_lift)
            rl.addWidget(self.btn_hang)
        self._lay = lay
        lay.addWidget(self.tiles, 0)             # плитка «Ещё» занимает пустое место над «Дополнительно»
        lay.addStretch(1)
        lay.addWidget(self.extra_box)            # «Дополнительно» с «Выход» — внизу панели
        for name, b in (("start", self.btn_start), ("stop", self.btn_stop), ("cancel_order", self.btn_cancel_order),
                        ("resume", self.btn_resume), ("move", self.btn_move), ("stop_all", self.btn_stop_all),
                        ("start_all", self.btn_start_all), ("off", self.btn_off),
                        ("receipt", self.btn_receipt), ("no_receipt", self.btn_no_receipt),
                        ("settle", self.btn_settle),
                        ("reorder", self.btn_reorder)):
            b.clicked.connect(lambda _=False, n=name: self.operation.emit(n))
        self.relook()
        self.update_for(0, None)

    def set_more_open(self, on: bool) -> None:
        """Плитка «Ещё» на месте имитатора и пустого места внизу панели; закрытие возвращает панель."""
        self.more_open = on
        self.btn_more.setChecked(on)
        if on:
            self.tiles.go(0)
        else:
            self.tiles.setVisible(False)                # сначала убрать плитку, потом возвращать группы
        self.last_box.setVisible(not on)                 # плитке нужно место: окно 1280×720 без прокрутки
        n = self._lay.count()
        self._lay.setStretch(n - 3, 1 if on else 0)     # плитка забирает всё свободное место, иначе — пустота
        self._lay.setStretch(n - 2, 0 if on else 1)
        self._show_emu(not on and self._emu_post(self.pump))
        if on:
            self.tiles.setVisible(True)                 # плитку показывать последней: окно не должно вырасти
        self._lay.invalidate()                          # иначе окно держит старый минимум высоты и растёт
        self.updateGeometry()
        w = self.parentWidget()
        while w is not None:
            if w.layout() is not None:
                w.layout().invalidate()
            w = w.parentWidget()

    def _show_emu(self, on: bool) -> None:
        """Строка «Снять кран / Повесить кран»; скрытая не занимает места."""
        if self.btn_lift is None:
            return
        for b in (self.btn_lift, self.btn_hang):
            b.setVisible(on)
        self.extra_box.layout().invalidate()
        self.extra_box.updateGeometry()

    def close_more(self) -> None:
        if self.more_open:
            self.set_more_open(False)

    def _item_chosen(self, name: str) -> None:
        self.close_more()
        self.page_requested.emit(name)

    def relook(self) -> None:
        """Шрифты и высоты кнопок по текущему размеру шрифта (макет: заголовок 16 px, кнопки от 44×44 px)."""
        self.header.setFont(px_font(16, bold=True))
        for g in self.findChildren(QGroupBox):
            g.setFont(px_font(13, bold=True))
        self.last.setFont(base_font())
        self.last.setObjectName("lastSale")
        self.last_box.layout().setContentsMargins(0, 0, 0, 0)
        self.last_box.setVisible(not self.more_open)    # открыта плитка «Ещё» — на месте последней продажи
        self.tiles.relook()
        small = set(self.extra_box.findChildren(QPushButton))
        for b in self.findChildren(QPushButton):
            if not self.tiles.isAncestorOf(b):                  # размеры кнопок плитки задаёт сама плитка
                b.setFont(button_font(12) if b in small else button_font())   # второстепенные — мельче
                b.setMinimumHeight(max(min_button(), px(44)))
                b.setMinimumWidth(px(96) if b in small else px(44))   # нижний ряд — одинаковые малые кнопки
        for g in (self.order_box, self.last_box, self.ops_box, self.all_box, self.extra_box):
            g.layout().setSpacing(px(8))
            g.layout().setContentsMargins(0, 0, 0, 0)       # поля задаёт QSS группы (макет: сетка 8 px)

    def held_nozzle(self, pump: int):
        return next((n for n in self.station.nozzles
                     if n.pump == pump and n.order is not None and n.order.held), None)

    def _on_post(self, pump: int):
        return [n for n in self.station.nozzles if n.pump == pump]

    def cancel_order_nozzle(self, pump: int):
        """«Отменить заказ»: на посту есть заказ в любом состоянии (удержанный, отправленный, налив — с остановом,
        недолив, «Сброс»), или рукав остановлен посреди налива без заказа (перезапуск программы) — налитое в журнал."""
        nozzles = self._on_post(pump)
        return (next((n for n in nozzles if n.order is not None), None)       # сначала рукав с заказом
                or next((n for n in nozzles if n.status.state == State.STOPPED), None))

    def emergency_nozzle(self, pump: int):
        """«Аварийный сброс заказа»: у рукава с отправленным (не удержанным) заказом нет связи. Налитое при «Сбросе»
        (по суммарнику) закрывается обычной «Отменить заказ» — данные известны."""
        return next((n for n in self._on_post(pump) if n.order is not None and not n.order.held
                     and n.order.reset_volume is None and self.station.link_lost(n)), None)

    def pumping(self, pump: int) -> bool:
        """На посту что-то льёт или разрешено: «Старт» невозможен, пока не подтверждён останов."""
        return any(n.status.state in (State.FUELING, State.AUTHORIZED) for n in self._on_post(pump))

    def resume_nozzle(self, pump: int):
        """«Долив»: ждёт оператора с недоливом; пост не заблокирован и не отключён («Стоп все» — без долива)."""
        if pump in self.station.blocked or pump in self.station.disabled:
            return None
        return next((n for n in self._on_post(pump)
                     if n.awaiting and Station.underfilled(n, n.status)), None)

    def awaiting_nozzle(self, pump: int):
        """Пост ждёт решения оператора (недолив или режим «always»): вместо «Заказ ГСМ» — «Чек» / «Без чека»."""
        return next((n for n in self._on_post(pump) if n.awaiting and n.order is not None), None)

    def allow_no_receipt(self, nz) -> bool:
        """Основание заказа допускает «Без чека» (фискальное правило — как у налива за прошлый раз)."""
        return bool((self.station.payments.get(nz.order.payment) or {}).get("allow_no_receipt"))

    def _emu_target(self, pump: int, up: bool):
        """Рукав поста на имитаторе, который снять (up) или повесить: сначала с заказом, иначе первый подходящий."""
        cands = [n for n in self._on_post(pump) if n.line.emulator is not None
                 and n.line.emulator.nozzles[n.addr].nozzle_up != up]
        return next((n for n in cands if n.order is not None), cands[0] if cands else None)

    def _emu_post(self, pump: int) -> bool:
        nozzles = self._on_post(pump)
        return bool(nozzles) and all(n.line.emulator is not None for n in nozzles)

    def emu_nozzle(self, up: bool) -> bool:
        """Снять / повесить кран выбранного поста на имитаторе. False — нечего (не имитатор или все уже так)."""
        if self.btn_lift is None or not self._emu_post(self.pump):
            return False
        nz = self._emu_target(self.pump, up)
        if nz is None:
            return False
        (nz.line.emulator.lift if up else nz.line.emulator.hang)(nz.addr)
        self.nozzle_changed.emit()
        return True

    def update_for(self, pump: int, view: PostView | None, sales_open: bool = True) -> None:
        self.pump = pump
        is_post = pump >= 1 and view is not None
        unpaid = is_post and view.unpaid
        if unpaid:
            self.header.setText(f"ТРК {pump} | ждёт оплаты {view.unpaid_amount} ₽")
        else:
            self.header.setText(f"ТРК {pump} | оформление нового заказа" if is_post else "Магазин")
        self.ops_box.setTitle(f"Операции ТРК {pump}" if pump >= 1 else "Операции ТРК")
        color = view.color if view else None
        self.btn_order.setEnabled(is_post and color in (PostColor.IDLE, PostColor.NOZZLE_UP))
        hold = self.awaiting_nozzle(pump) if is_post else None      # недолив: решение оператора на самом посту
        wait = is_post and (view.receipt_wait or hold is not None)  # вместо «Заказ ГСМ» — «Чек» / «Без чека»
        self.btn_order.setVisible(not wait and not unpaid)
        self.btn_settle.setVisible(bool(unpaid))
        self.btn_settle.setEnabled(bool(unpaid))
        self.btn_receipt.setVisible(wait)
        refund = (underfill_refund(hold) if hold is not None and not view.receipt_wait
                  and hold.order.payment in cashless_names(self.bases) and Station.underfilled(hold, hold.status)
                  else Decimal(0))
        self.btn_receipt.setText(f"Чек, возврат {fmt_money(refund)} ₽" if refund > 0 else "Чек")   # безнал: вернуть на карту
        self.btn_no_receipt.setVisible(bool(is_post and (view.receipt_wait or (hold is not None
                                                                              and self.allow_no_receipt(hold)))))
        if self._last_stale or pump != self._last_pump:
            self.refresh_last()
        self.btn_reorder.setEnabled(bool(
            is_post and color in (PostColor.IDLE, PostColor.NOZZLE_UP) and not wait and not unpaid
            and self.last_row is not None and reorder_from(self.last_row) is not None
            and not any(n.order is not None for n in self._on_post(pump))))
        self.btn_goods.setEnabled(False)
        sent = is_post and any(n.order is not None and not n.order.held for n in self._on_post(pump))
        self.btn_move.setEnabled(is_post and self.held_nozzle(pump) is not None)    # переносится только удержанный
        self.btn_move.setToolTip(MOVE_SENT_TIP if sent else "")
        self.btn_start.setEnabled(is_post and self.held_nozzle(pump) is not None
                                  and color != PostColor.WRONG_FUEL)      # снят пистолет не того топлива
        # иерархия: «Готов к пуску» — «Пуск» главный; в остальных (налив и пр.) заметнее «Стоп»
        set_kind(self.btn_start, "primary" if color in (PostColor.DOSE_SET, PostColor.DOSE_UP) else "")
        # «Стоп» блокирует пост и останавливает налив; на заблокированном посту та же кнопка — «Старт»
        self.btn_stop.setEnabled(is_post and color != PostColor.DISABLED)
        self.btn_stop.setText("Старт" if color == PostColor.BLOCKED and not self.pumping(pump) else "Стоп")
        self.btn_cancel_order.setEnabled(is_post and self.cancel_order_nozzle(pump) is not None)
        emergency = is_post and self.emergency_nozzle(pump) is not None
        self.btn_cancel_order.setText(EMERGENCY_TEXT if emergency else CANCEL_TEXT)
        self.btn_cancel_order.setToolTip(EMERGENCY_TIP if emergency else CANCEL_TIP)
        self.btn_resume.setEnabled(is_post and self.resume_nozzle(pump) is not None)
        self.btn_stop_all.setEnabled(True)
        self.btn_start_all.setEnabled(True)
        self.btn_off.setEnabled(is_post)
        self.btn_off.setText("Включить" if color == PostColor.DISABLED else "Отключить")
        if self.btn_lift is not None:
            emu = is_post and self._emu_post(pump)
            self._show_emu(emu and not self.more_open)
            self.btn_lift.setEnabled(emu and self._emu_target(pump, True) is not None)
            self.btn_hang.setEnabled(emu and self._emu_target(pump, False) is not None)
        if not sales_open:                       # смена закрыта: отпуска нет; «Стоп», «Отменить заказ» — как были
            for b in (self.btn_order, self.btn_reorder, self.btn_start, self.btn_resume, self.btn_move):
                b.setEnabled(False)
                b.setToolTip(SHIFT_CLOSED_TEXT)
        else:
            for b in (self.btn_order, self.btn_reorder, self.btn_start, self.btn_resume, self.btn_move):
                if b.toolTip() == SHIFT_CLOSED_TEXT:
                    b.setToolTip("")

    def mark_last_stale(self) -> None:
        """Налив записан в журнал: при следующем update_for перечитать последнюю продажу."""
        self._last_stale = True

    def refresh_last(self) -> None:
        self._last_pump, self._last_stale = self.pump, False
        row = next((r for r in self.journal.recent(200) if r["pump"] == self.pump), None) if self.pump else None
        self.last_row = row
        if row is None:
            self.last.setText("—")
            return
        try:
            when = datetime.fromisoformat(row["finished"]).strftime("%H:%M")
        except ValueError:
            when = ""
        text = f"{row['fuel']} · {fmt_liters(Decimal(row['volume']))} л · {fmt_money(Decimal(row['amount']))} ₽"
        try:
            discount = Decimal(row.get("discount") or 0)
        except ArithmeticError:
            discount = Decimal(0)
        if discount > 0:
            text += f" · Скидка −{fmt_money(discount)} ₽"
        text += f" · {when}"
        try:
            refund = Decimal(str(row.get("refund") or 0))
        except ArithmeticError:
            refund = Decimal(0)
        if refund > 0 and row.get("underfilled") == "1":
            text += f"\nВозврат клиенту {fmt_money(refund)} ₽"
            if row.get("auto_closed") == "1":
                text += " · закрыто автоматически"
        self.last.setText(text)
