"""Окно «Цены ГСМ» (раздел 10 спецификации): новые цены топлива при закрытой смене, запись конфига, рассылка на ТРК.

Проверка и план, запись и рассылка — `shift/prices.py`; применение — `MainMenu.apply_config` (станция
пересобирается). Станцию и конфиг окно берёт у главного меню при каждом действии и не хранит.
Рассылка — в рабочем потоке после первого круга опроса новой станции (до него все пистолеты «нет связи»).
Подтверждение оператора — статический `ask_confirm` (в тестах подменяется)."""

from __future__ import annotations

import threading
import time
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..bases import ws_settings
from ..protocols.common import State
from ..shift.prices import BAD_PRICE, CLOSED_ONLY, apply_prices, broadcast, plan_prices, sent_text, warnings_for
from . import theme

COLS = ["Топливо", "Текущая цена, ₽", "Новая цена, ₽"]
SENDING = "Рассылка цен на ТРК…"
NO_CHANGES = "Цены не изменились"
ROW_H = 44                                      # крупные строки (как поля окна «Инкассация»)
OPS_TEXT = "Цены не изменены — идут операции: "


def _price(text) -> Decimal | None:
    try:
        return Decimal(str(text).strip().replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def _comma(value: Decimal | None) -> str:
    return "" if value is None or not value.is_finite() else str(value.quantize(Decimal("0.01"))).replace(".", ",")


def ask_confirm(parent, lines: list[str], warnings: list[str]) -> bool:
    text = "Изменить цены?\n\n" + "\n".join(lines)
    if warnings:
        text += "\n\nВнимание:\n" + "\n".join(warnings)
    box = QMessageBox(QMessageBox.Question, "Цены ГСМ", text, QMessageBox.Yes | QMessageBox.No, parent)
    box.button(QMessageBox.Yes).setText("ДА")
    box.button(QMessageBox.No).setText("НЕТ")
    return box.exec() == QMessageBox.Yes


class PricesDialog(QDialog):
    sent = Signal(str)                          # итог рассылки из рабочего потока
    ask_confirm = staticmethod(ask_confirm)     # (parent, строки «АИ-92: 61,50 → 62,00», предупреждения) -> bool
    BROADCAST_WAIT_S = 5.0                      # сколько ждать связи с пистолетами новой станции

    def __init__(self, menu):
        super().__init__()
        self.setWindowTitle("Цены ГСМ")
        self.setFont(theme.px_font(16))
        self.menu = menu
        self.busy = False
        self.head_label = QLabel("Цены ГСМ")
        self.head_label.setObjectName("tankHead")
        self.head_label.setFont(theme.px_font(21, bold=True))
        self.head_label.setAlignment(Qt.AlignCenter)
        self.head_label.setStyleSheet(f"QLabel#tankHead{{background:{theme.tok('ptitle-bg')};"
                                      f"color:{theme.tok('ptitle-text')};border-radius:{theme.px(8)}px;"
                                      f"padding:{theme.px(10)}px;}}")
        self.state_label = QLabel()
        self.state_label.setWordWrap(True)
        self.state_label.setStyleSheet(f"font-size:{theme.px(16)}px;color:{theme.tok('red_msg')[0]};")
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setFont(theme.num_font(17))                  # крупно; без прокруток — высота по строкам
        self.table.horizontalHeader().setStyleSheet(f"QHeaderView::section{{font-size:{theme.px(15)}px;"
                                                    f"font-weight:bold;}}")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setMinimumHeight(theme.px(40))
        self.table.verticalHeader().setDefaultSectionSize(theme.px(ROW_H))
        self.table.setStyleSheet(f"QTableWidget::item{{padding:0 {theme.px(12)}px;}}")
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {theme.tok('red_msg')[0]};")
        self.result_label = QLabel()
        self.result_label.setWordWrap(True)
        self.btn_save, self.btn_close = QPushButton("СОХРАНИТЬ"), QPushButton("ЗАКРЫТЬ")
        for b in (self.btn_save, self.btn_close):
            b.setFont(theme.button_font(16))
            b.setMinimumSize(theme.px(150), theme.px(46))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.btn_save)
        row.addWidget(self.btn_close)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.px(20), theme.px(16), theme.px(20), theme.px(16))
        lay.setSpacing(theme.px(12))
        lay.addWidget(self.head_label)
        lay.addWidget(self.state_label)
        lay.addWidget(self.table)
        lay.addWidget(self.error_label)
        lay.addWidget(self.result_label)
        lay.addLayout(row)
        self.btn_save.clicked.connect(self.save)
        self.btn_close.clicked.connect(self.reject)
        self.sent.connect(self._sent)
        self.setMinimumWidth(theme.px(640))
        self.fill()

    def _fit(self) -> None:
        """Таблица — во все строки (без прокрутки), окно — не меньше содержимого."""
        t = self.table
        h = t.horizontalHeader().height() if t.horizontalHeader().isVisible() else 0
        h = max(h, t.horizontalHeader().sizeHint().height(), t.horizontalHeader().minimumHeight())
        t.setFixedHeight(h + sum(t.rowHeight(r) for r in range(t.rowCount())) + 2 * t.frameWidth() + 2)
        for lb in (self.error_label, self.result_label):
            lb.setVisible(bool(lb.text()))         # пустые строки места не занимают
        self.layout().activate()
        need = self.layout().totalSizeHint()
        if need.height() > self.height() or need.width() > self.width():
            self.resize(max(self.width(), need.width()), max(self.height(), need.height()))

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._fit()

    def _open(self) -> bool:
        return self.menu.shift.is_open

    def _source(self) -> dict:
        """Конфиг, от которого считаются цены: тот же, что открывает «Параметры системы» — сохранённые, но ещё
        не применённые настройки не теряются (запись цен и пересборка включают их)."""
        m = self.menu
        return m._pending or m._saved or m.config

    def fill(self) -> None:
        is_open = self._open()
        self.state_label.setText(CLOSED_ONLY if is_open else "")
        self.state_label.setVisible(is_open)
        fuels = self._source().get("fuels") or []
        self.table.setRowCount(len(fuels))
        for r, f in enumerate(fuels):
            current = _comma(_price(f.get("price")))
            name = QTableWidgetItem(str(f.get("name", "")))
            old = QTableWidgetItem(current)
            for item in (name, old):
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            new = QTableWidgetItem(current)
            if is_open:
                new.setFlags(new.flags() & ~Qt.ItemIsEditable)
            bold = self.table.font()
            bold.setBold(True)
            name.setFont(bold)
            for item in (old, new):
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            for col, item in enumerate((name, old, new)):
                self.table.setItem(r, col, item)
        self.btn_save.setEnabled(not is_open and not self.busy)
        self._fit()

    def _new_prices(self) -> tuple[dict[str, Decimal], list[str]]:
        new: dict[str, Decimal] = {}
        errors: list[str] = []
        for r in range(self.table.rowCount()):
            name = self.table.item(r, 0).text()
            value = _price(self.table.item(r, 2).text())
            if value is None:
                errors.append(f"«{name}»: {BAD_PRICE}")
            else:
                new[name] = value
        return new, errors

    def save(self) -> None:
        try:
            self._save()
        finally:
            self._fit()                         # появились ошибки / итог — окно подрастает

    def _save(self) -> None:
        if self.busy:
            return
        menu = self.menu
        self.error_label.clear()
        self.result_label.clear()
        if self._open():
            self.error_label.setText(CLOSED_ONLY)
            self.fill()
            return
        new, errors = self._new_prices()
        source = self._source()
        cfg_new, lines, plan_errors = plan_prices(source, new) if not errors else (None, [], [])
        errors += plan_errors
        if errors:
            self.error_label.setText("\n".join(errors))
            return
        if not lines:
            self.result_label.setText(NO_CHANGES)
            return
        if not type(self).ask_confirm(self, lines, warnings_for(cfg_new)):
            return
        ops = menu._apply_blockers()             # станция пересобирается: идущие операции не трогаем
        if ops:
            self.error_label.setText(OPS_TEXT + ", ".join(ops))
            return
        old = {f.get("name"): _price(f.get("price")) for f in source.get("fuels") or []}
        changes = [(f["name"], old.get(f["name"]), _price(f["price"])) for f in cfg_new.get("fuels") or []
                   if f.get("name") in new and old.get(f["name"]) != _price(f["price"])]
        session = getattr(menu, "session", None)
        by = session.full_name if session is not None else str(ws_settings(source).get("cashier") or "")
        try:
            rids = apply_prices(menu.shift.sj, menu.config_path, cfg_new, changes, by, self._open())
        except (ValueError, OSError) as e:
            self.error_label.setText(str(e))
            return
        if not menu.apply_config(cfg_new):      # ошибку показало главное меню; цены уйдут после исправления
            self.fill()
            return
        self.busy = True
        self.fill()
        self.result_label.setText(SENDING)
        self._broadcast(menu.station, {fuel for fuel, _, _ in changes}, rids)

    def _broadcast(self, station, fuels: set[str], rids: list[int]) -> None:
        sj = self.menu.shift.sj
        wait_s = self.BROADCAST_WAIT_S

        def work():
            targets = [nz for nz in station.nozzles if nz.fuel in fuels]
            end = time.monotonic() + wait_s
            while time.monotonic() < end and any(nz.status.state == State.OFFLINE for nz in targets):
                time.sleep(0.05)                # первый круг опроса новой станции
            ok, failed = broadcast(station, fuels)
            for rid in rids:
                sj.set_price_sent(rid, {"ok": ok, "failed": failed})
            try:
                self.sent.emit(sent_text(ok, failed))
            except RuntimeError:                # окно уже закрыто — итог записан в журнал цен
                pass

        threading.Thread(target=work, name="prices-broadcast", daemon=True).start()

    def _sent(self, text: str) -> None:
        self.busy = False
        self.result_label.setText(text)
        self.fill()

    def reject(self) -> None:
        if not self.busy:                       # окно ждёт итога рассылки
            super().reject()
