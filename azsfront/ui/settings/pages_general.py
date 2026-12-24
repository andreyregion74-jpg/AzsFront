"""Страницы окна «Параметры системы»: «Управление», «Реквизиты», «Основания оплаты» (и карточка основания)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QMessageBox, QPushButton, QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ...bases import diag_settings, shift_settings, ws_settings
from ...stationcfg import CLOSE_TIMEOUT_MAX, TAX_SYSTEMS
from .common import Page, grey_label, make_combo, set_combo

CLOSE_TIMEOUT = 30              # срок при включении «Закрывать без оператора», с
CLOSE_MODES = [("never", "сразу, без оператора"), ("underfill", "оператор — только при недоливе"),
               ("always", "всегда оператор (чек в конце налива)")]
START_MODES = [("confirm", "с подтверждением"), ("auto", "авто")]
ORDER_UNITS = [("money", "рубли"), ("liters", "литры")]
ROUNDING = [("down", "вниз"), ("up", "вверх (в пользу клиента)")]
KINDS = [("cash", "наличный"), ("cashless", "безналичный")]


class _Guarded(Page):
    """Страница с защитой от `changed` при перезаполнении полей из рабочей копии."""

    def __init__(self, page_id: str, title: str, parent=None):
        super().__init__(page_id, title, parent)
        self.cfg: dict = {}
        self._loading = False

    def _edited(self) -> None:
        """Пользователь изменил поле: убрать красную подпись и сообщить окну."""
        if self._loading:
            return
        self.clear_error()
        self.changed.emit()


# --- Управление ---------------------------------------------------------------------------------------
class ControlPage(_Guarded):
    def __init__(self, page_id: str = "control", parent=None):
        super().__init__(page_id, "Управление", parent)
        form = QFormLayout()
        self.start_mode = make_combo(START_MODES)
        form.addRow("Режим пуска", self.start_mode)
        self.order_unit = make_combo(ORDER_UNITS)
        form.addRow("Заказ по умолчанию", self.order_unit)
        self.liters_confirm = QSpinBox()
        self.liters_confirm.setRange(1, 10000)
        self.liters_confirm.setSuffix(" л")
        form.addRow("Переспрашивать литры больше", self.liters_confirm)
        self.stale_minutes = QSpinBox()
        self.stale_minutes.setRange(1, 1440)
        self.stale_minutes.setSuffix(" мин")
        form.addRow("Незавершённый заказ, мин", self.stale_minutes)
        self.money_rounding = make_combo(ROUNDING)
        form.addRow("Округление дозы при заказе в рублях", self.money_rounding)
        self.money_confirm = QSpinBox()
        self.money_confirm.setRange(1, 10_000_000)
        self.money_confirm.setSuffix(" ₽")
        form.addRow("Переспрашивать заказ больше", self.money_confirm)
        self.pick_lifted_fuel = QCheckBox("Выбирать продукт снятого пистолета")
        form.addRow(self.pick_lifted_fuel)
        self.close_confirm = make_combo(CLOSE_MODES)
        form.addRow("Закрытие налива (по умолчанию)", self.close_confirm)
        self.poll_interval = QDoubleSpinBox()
        self.poll_interval.setRange(0.05, 5)
        self.poll_interval.setSingleStep(0.05)
        self.poll_interval.setDecimals(2)
        self.poll_interval.setSuffix(" с")
        form.addRow("Пауза между циклами опроса", self.poll_interval)
        self.columns = QSpinBox()
        self.columns.setRange(1, 8)
        form.addRow("Плиток в ряду (пульт ТРК)", self.columns)
        self.free_receipt = QCheckBox("Разрешить произвольный чек")
        form.addRow(self.free_receipt)
        self.beep_on_lift = QCheckBox("Звуковой сигнал при снятии пистолета")
        form.addRow(self.beep_on_lift)
        form.addRow(QLabel("Смена"))
        self.counter_tolerance = QDoubleSpinBox()
        self.counter_tolerance.setRange(0, 100)
        self.counter_tolerance.setDecimals(2)
        self.counter_tolerance.setSingleStep(0.05)
        form.addRow("Допуск расхождения счётчиков, л", self.counter_tolerance)
        self.cash_required = QCheckBox("Обязательный ввод движения наличных")
        form.addRow(self.cash_required)
        self.reports_dir = QLineEdit()
        self.btn_browse = QPushButton("Обзор…")
        folder = QHBoxLayout()
        folder.addWidget(self.reports_dir, 1)
        folder.addWidget(self.btn_browse)
        form.addRow("Папка отчётов", folder)
        self.body.addLayout(form)
        box = QGroupBox("Диагностика и резервные копии")
        dform = QFormLayout(box)
        self.exchange_log = QCheckBox("Вести подробный журнал обмена (колонки, касса, события продажи)")
        dform.addRow(self.exchange_log)
        self.backup_auto = QCheckBox("Резервная копия базы и настроек при запуске и закрытии смены")
        dform.addRow(self.backup_auto)
        self.backup_keep = QSpinBox()
        self.backup_keep.setRange(1, 100)
        dform.addRow("Хранить копий", self.backup_keep)
        diag_buttons = QHBoxLayout()
        self.btn_collect = QPushButton("Собрать журнал для отправки…")
        self.btn_backup = QPushButton("Резервная копия сейчас")
        diag_buttons.addWidget(self.btn_collect)
        diag_buttons.addWidget(self.btn_backup)
        diag_buttons.addStretch(1)
        dform.addRow(diag_buttons)
        self.body.addWidget(box)
        self.body.addStretch(1)
        for name in ("exchange_log", "backup_auto"):
            getattr(self, name).toggled.connect(self._write)
            self.fields[name] = getattr(self, name)
        self.backup_keep.valueChanged.connect(self._write)
        self.fields["backup_keep"] = self.backup_keep
        self.btn_collect.clicked.connect(self._collect)
        self.btn_backup.clicked.connect(self._backup)
        for name in ("start_mode", "order_unit", "money_rounding", "close_confirm"):
            getattr(self, name).currentIndexChanged.connect(self._write)
            self.fields[name] = getattr(self, name)
        for name in ("liters_confirm", "stale_minutes", "money_confirm", "poll_interval", "columns"):
            getattr(self, name).valueChanged.connect(self._write)
            self.fields[name] = getattr(self, name)
        self.pick_lifted_fuel.toggled.connect(self._write)
        self.free_receipt.toggled.connect(self._write)
        self.fields["free_receipt"] = self.free_receipt
        self.beep_on_lift.toggled.connect(self._write)
        self.fields["beep_on_lift"] = self.beep_on_lift
        self.fields["pick_lifted_fuel"] = self.pick_lifted_fuel
        for name in ("reports_dir",):
            getattr(self, name).textChanged.connect(self._write)
            self.fields[name] = getattr(self, name)
        self.counter_tolerance.valueChanged.connect(self._write)
        self.fields["counter_tolerance"] = self.counter_tolerance
        self.cash_required.toggled.connect(self._write)
        self.fields["cash_required"] = self.cash_required
        self.btn_browse.clicked.connect(self._browse)

    choose_dir = staticmethod(lambda parent, start: QFileDialog.getExistingDirectory(parent, "Папка отчётов", start))
    # (родитель, с чего начать) -> выбранная папка; пустая строка — отмена (в тестах подменяется)

    save_file = staticmethod(lambda parent, start: QFileDialog.getSaveFileName(
        parent, "Журнал для отправки", start, "Архив zip (*.zip)")[0])
    # (родитель, имя файла по умолчанию) -> выбранный путь; пустая строка — отмена (в тестах подменяется)
    inform = staticmethod(lambda parent, title, text: QMessageBox.information(parent, title, text))

    def _menu(self):
        """Главное меню (родитель окна настроек) — у него журнал, папки и сборка; None, если окно открыто отдельно."""
        win = self.window()
        menu = win.parent() if win is not None else None
        return menu if hasattr(menu, "collect_log") else None

    def _collect(self) -> None:
        """«Собрать журнал для отправки»: zip с журналами обмена, настройками без паролей и сведениями о программе."""
        menu = self._menu()
        if menu is None:
            self.inform(self, "Журнал", "Журнал можно собрать из главного меню программы.")
            return
        name = f"Журнал АЗС {datetime.now():%d_%m_%Y %H_%M}.zip"
        out = type(self).save_file(self, str(menu.data_dir / name))
        if not out:
            return
        try:
            path = menu.collect_log(Path(out))
        except OSError as e:
            self.inform(self, "Журнал", f"Журнал не собран: {e}")
            return
        self.inform(self, "Журнал", f"Журнал собран:\n{path}\n\nОтправьте этот файл разработчику.")

    def _backup(self) -> None:
        menu = self._menu()
        if menu is None:
            self.inform(self, "Резервная копия", "Копию можно сделать из главного меню программы.")
            return
        dest = menu.backup_now("по кнопке")
        self.inform(self, "Резервная копия", f"Копия сохранена:\n{dest}" if dest is not None
                    else "Копия не сделана — подробности в журнале обмена (если он включён).")

    def _browse(self) -> None:
        """«Обзор…»: относительный путь поля — от папки `config.json`; выбранная папка записывается абсолютной."""
        start = self.reports_dir.text().strip()
        config = getattr(self.window(), "path", None)
        if start and config is not None and not Path(start).is_absolute():
            start = str(Path(config).parent / start)
        chosen = type(self).choose_dir(self, start)
        if chosen:
            self.reports_dir.setText(chosen)

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        ws = ws_settings(cfg)
        self._loading = True
        try:
            set_combo(self.start_mode, ws["start_mode"])
            set_combo(self.order_unit, ws["order_unit"])
            self.liters_confirm.setValue(int(ws["liters_confirm"]))
            self.stale_minutes.setValue(int(ws["stale_minutes"]))
            set_combo(self.money_rounding, ws["money_rounding"])
            self.money_confirm.setValue(int(ws["money_confirm"]))
            self.pick_lifted_fuel.setChecked(bool(ws["pick_lifted_fuel"]))
            self.free_receipt.setChecked(bool(ws["free_receipt"]))
            self.beep_on_lift.setChecked(bool(ws["beep_on_lift"]))
            sh = shift_settings(cfg)
            self.counter_tolerance.setValue(float(sh["counter_tolerance"]))
            self.cash_required.setChecked(sh["cash_required"])
            self.reports_dir.setText(str(sh["reports_dir"] or ""))
            dg = diag_settings(cfg)
            self.exchange_log.setChecked(dg["exchange_log"])
            self.backup_auto.setChecked(dg["backup"])
            self.backup_keep.setValue(dg["backup_keep"])
            set_combo(self.close_confirm, cfg.get("close_confirm", "underfill"))
            self.poll_interval.setValue(float(cfg.get("poll_interval", 0.25)))
            self.columns.setValue(min(8, max(1, int(cfg.get("columns", 4)))))
        finally:
            self._loading = False

    def _write(self, *_args) -> None:
        if self._loading:
            return
        ws = self.cfg.setdefault("workstation", {})
        ws["start_mode"] = self.start_mode.currentData()
        ws["order_unit"] = self.order_unit.currentData()
        ws["liters_confirm"] = self.liters_confirm.value()
        ws["stale_minutes"] = self.stale_minutes.value()
        ws["money_rounding"] = self.money_rounding.currentData()
        ws["money_confirm"] = self.money_confirm.value()
        ws["pick_lifted_fuel"] = self.pick_lifted_fuel.isChecked()
        ws["free_receipt"] = self.free_receipt.isChecked()
        ws["beep_on_lift"] = self.beep_on_lift.isChecked()
        self.cfg["shift"] = {"counter_tolerance": f"{self.counter_tolerance.value():.2f}",
                             "cash_required": self.cash_required.isChecked(),
                             "reports_dir": self.reports_dir.text().strip()}
        self.cfg["diagnostics"] = {"exchange_log": self.exchange_log.isChecked(),
                                   "backup": self.backup_auto.isChecked(), "backup_keep": self.backup_keep.value()}
        self.cfg["close_confirm"] = self.close_confirm.currentData()
        self.cfg["poll_interval"] = round(self.poll_interval.value(), 2)
        self.cfg["columns"] = self.columns.value()
        self._edited()


# --- Реквизиты ----------------------------------------------------------------------------------------
class RequisitesPage(_Guarded):
    COLUMNS = ["Код", "Наименование", "ИНН", "Система налогообложения"]

    def __init__(self, page_id: str = "requisites", parent=None):
        super().__init__(page_id, "Реквизиты", parent)
        form = QFormLayout()
        self.station = QLineEdit()
        form.addRow("Название АЗС", self.station)
        self.station_no = QLineEdit()
        form.addRow("№ АЗС", self.station_no)
        self.body.addLayout(form)
        self.body.addWidget(QLabel("Юридические лица"))
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.body.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_button = QPushButton("Добавить")
        self.delete_button = QPushButton("Удалить")
        row.addWidget(self.add_button)
        row.addWidget(self.delete_button)
        row.addStretch(1)
        self.body.addLayout(row)
        self.fields.update({"station": self.station, "station_no": self.station_no, "code": self.table})
        self.station.textChanged.connect(self._write_head)
        self.station_no.textChanged.connect(self._write_head)
        self.table.itemChanged.connect(self._item_changed)
        self.add_button.clicked.connect(self._add)
        self.delete_button.clicked.connect(self._delete)

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self._loading = True
        try:
            self.station.setText(str(cfg.get("station", "")))
            self.station_no.setText(str(cfg.get("station_no", "")))
            self._fill_table()
        finally:
            self._loading = False

    def _entities(self) -> list[dict]:
        return self.cfg.setdefault("legal_entities", [])

    def _fill_table(self) -> None:
        self.table.setRowCount(0)
        for e in self._entities():
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(str(e.get("code", ""))))
            self.table.setItem(r, 1, QTableWidgetItem(str(e.get("name", ""))))
            self.table.setItem(r, 2, QTableWidgetItem(str(e.get("inn", ""))))
            box = QComboBox()
            box.addItems(TAX_SYSTEMS)
            tax = e.get("tax_system", TAX_SYSTEMS[0])
            box.setCurrentIndex(TAX_SYSTEMS.index(tax) if tax in TAX_SYSTEMS else 0)
            box.currentIndexChanged.connect(lambda _i, b=box: self._tax_changed(b))
            self.table.setCellWidget(r, 3, box)

    def _write_head(self, *_args) -> None:
        if self._loading:
            return
        self.cfg["station"] = self.station.text()
        self.cfg["station_no"] = self.station_no.text()
        self._edited()

    def _add(self) -> None:
        entities = self._entities()
        code = max((int(e.get("code") or 0) for e in entities), default=0) + 1
        entities.append({"code": code, "name": "Новое юрлицо", "inn": "", "tax_system": TAX_SYSTEMS[0]})
        self._loading = True
        try:
            self._fill_table()
        finally:
            self._loading = False
        self.table.selectRow(len(entities) - 1)
        self._edited_always()

    def _edited_always(self) -> None:
        self.clear_error()
        self.changed.emit()

    def _row_of(self, widget: QWidget) -> int:
        return next((r for r in range(self.table.rowCount()) if self.table.cellWidget(r, 3) is widget), -1)

    def _tax_changed(self, box: QComboBox) -> None:
        r = self._row_of(box)
        if self._loading or r < 0:
            return
        self._entities()[r]["tax_system"] = box.currentText()
        self._edited()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        r, col = item.row(), item.column()
        entity = self._entities()[r]
        text = item.text().strip()
        if col == 0:
            problem = None
            try:
                code = int(text)
            except ValueError:
                problem = "Код юрлица — целое число"
            else:
                if any(e is not entity and e.get("code") == code for e in self._entities()):
                    problem = f"Код юрлица {code} уже есть"
            if problem:
                self._loading = True
                item.setText(str(entity.get("code", "")))
                self._loading = False
                self.show_error(problem, "code")
                return
            old = entity.get("code")
            entity["code"] = code
            for fuel in self.cfg.get("fuels") or []:      # ссылки топлива следуют за кодом
                if fuel.get("legal_entity") == old:
                    fuel["legal_entity"] = code
        else:
            entity[("code", "name", "inn")[col]] = item.text()
        self._edited()

    def _delete(self) -> None:
        r = self.table.currentRow()
        if r < 0:
            return
        entity = self._entities()[r]
        used = [str(f.get("name", "")) for f in self.cfg.get("fuels") or []
                if f.get("legal_entity") is not None and f.get("legal_entity") == entity.get("code")]
        if used:
            self.show_error(f"Юрлицо используется в топливе: {', '.join(used)}", "code")
            return
        del self._entities()[r]
        self._loading = True
        try:
            self._fill_table()
        finally:
            self._loading = False
        self._edited_always()


# --- Основания оплаты ---------------------------------------------------------------------------------
class PaymentCard(Page):
    """Карточка одного основания (узел «payment:<имя>»); живёт внутри `PaymentsPage`."""

    def __init__(self, page_id: str = "payment:", parent=None):
        super().__init__(page_id, "Основание оплаты", parent)
        self.title_bar.hide()
        self.cfg: dict = {}
        self.key = ""
        self._loading = False
        form = QFormLayout()
        self.name = QLineEdit()
        form.addRow("Наименование", self.name)
        self.short = QLineEdit()
        self.short.setMaxLength(8)
        form.addRow("Сокращение", self.short)
        self.code = QLineEdit()
        form.addRow("Внешний код", self.code)
        self.kind = make_combo(KINDS)
        form.addRow("Тип", self.kind)
        self.fuel = QCheckBox("Топливо")
        self.goods = QCheckBox("Товары")
        uses = QHBoxLayout()
        uses.addWidget(self.fuel)
        uses.addWidget(self.goods)
        uses.addStretch(1)
        form.addRow("Применяется для", uses)
        self.default = QCheckBox("Основание по умолчанию")
        form.addRow(self.default)
        self.hidden = QCheckBox("Скрытое (работает, но оператор его не видит — например, оплата из приложения)")
        form.addRow(self.hidden)
        self.blocked = QCheckBox("Заблокировано (основание не используется)")
        form.addRow(self.blocked)
        self.tech = QCheckBox("Технологический отпуск")
        form.addRow(self.tech)
        self.close_confirm = make_combo([("", "как в «Управлении»")] + CLOSE_MODES)
        form.addRow("Закрытие налива", self.close_confirm)
        self.close_auto = QCheckBox("Закрывать без оператора через")
        self.close_auto.setToolTip("Никто не нажал «Долив» или «Отменить заказ» — продажа закроется сама по факту налива.\n"
                                   "После «Стоп» пост сам не закрывается. 0 с — закрывать сразу.")
        self.close_timeout = QSpinBox()
        self.close_timeout.setRange(0, CLOSE_TIMEOUT_MAX)
        self.close_timeout.setSuffix(" с")
        form.addRow(self.close_auto, self.close_timeout)
        self.receipt = QCheckBox("Печатать чек")
        form.addRow(self.receipt)
        self.allow_no_receipt = QCheckBox("Разрешить «Без чека»")
        form.addRow(self.allow_no_receipt)
        self.postpay = QCheckBox("Постоплата")
        form.addRow(self.postpay)
        self.body.addLayout(form)
        self.body.addStretch(1)
        self.fields.update({"name": self.name, "short": self.short, "code": self.code, "kind": self.kind,
                            "default": self.default, "hidden": self.hidden, "blocked": self.blocked,
                            "tech": self.tech, "close_confirm": self.close_confirm, "close_timeout": self.close_timeout,
                            "receipt": self.receipt, "allow_no_receipt": self.allow_no_receipt,
                            "postpay": self.postpay})
        self.receipt.toggled.connect(lambda v: self._set("receipt", bool(v)))
        self.allow_no_receipt.toggled.connect(lambda v: self._set("allow_no_receipt", bool(v)))
        self.postpay.toggled.connect(lambda v: self._set("postpay", bool(v)))
        self.postpay.toggled.connect(lambda _v: self._show_receipt_flags())
        self.name.editingFinished.connect(self._rename)
        self.short.textChanged.connect(lambda t: self._set("short", t))
        self.code.textChanged.connect(lambda t: self._set("code", t))
        self.kind.currentIndexChanged.connect(lambda _i: self._set("kind", self.kind.currentData()))
        self.fuel.toggled.connect(lambda v: self._set("fuel", bool(v)))
        self.goods.toggled.connect(lambda v: self._set("goods", bool(v)))
        self.close_confirm.currentIndexChanged.connect(self._write_close)
        self.close_auto.toggled.connect(self._write_timeout)
        self.close_timeout.valueChanged.connect(self._write_timeout)
        self.default.toggled.connect(self._toggle_default)
        self.hidden.toggled.connect(lambda v: self._toggle_hidden("hidden", bool(v)))
        self.blocked.toggled.connect(lambda v: self._toggle_hidden("blocked", bool(v)))
        self.tech.toggled.connect(self._toggle_tech)
        self._build_discounts()

    # --- скидки основания (коды из cfg["discounts"] в порядке применения) ---------------------------
    choose_discount = staticmethod(lambda parent, items: _choose_discount(parent, items))
    # (родитель, [(код, «код — название»)]) -> выбранный код или None (в тестах подменяется)

    def _build_discounts(self) -> None:
        self.discount_group = QGroupBox("Скидки")
        lay = QHBoxLayout(self.discount_group)
        self.discount_list = QListWidget()
        self.discount_list.setMaximumHeight(160)
        lay.addWidget(self.discount_list, 1)
        col = QVBoxLayout()
        self.discount_add = QPushButton("Добавить…")
        self.discount_remove = QPushButton("Убрать")
        self.discount_up = QPushButton("Выше")
        self.discount_down = QPushButton("Ниже")
        for button in (self.discount_add, self.discount_remove, self.discount_up, self.discount_down):
            col.addWidget(button)
        col.addStretch(1)
        lay.addLayout(col)
        self.body.insertWidget(self.body.count() - 1, self.discount_group)      # в конце формы, перед растяжкой
        self.fields["discounts"] = self.discount_list
        self.discount_add.clicked.connect(self._add_discount)
        self.discount_remove.clicked.connect(self._remove_discount)
        self.discount_up.clicked.connect(lambda: self._move_discount(-1))
        self.discount_down.clicked.connect(lambda: self._move_discount(1))

    def _discount_names(self) -> dict:
        out = {}
        for d in self.cfg.get("discounts") or []:
            code = d.get("code") if isinstance(d, dict) else None
            if isinstance(code, int) and not isinstance(code, bool):
                out.setdefault(code, str(d.get("name", "")))
        return out

    def _attached(self) -> list:
        ids = self.basis.get("discounts")
        return list(ids) if isinstance(ids, list) else []

    def _fill_discounts(self, current: int = -1) -> None:
        names = self._discount_names()
        self.discount_list.clear()
        for code in self._attached():
            self.discount_list.addItem(f"{code} — {names[code]}" if code in names
                                       else f"{code} — (нет такой скидки)")
        if 0 <= current < self.discount_list.count():
            self.discount_list.setCurrentRow(current)
        self.discount_group.setHidden(bool(self.basis.get("tech")))      # у технологического скидок нет

    def _write_discounts(self, ids: list, current: int = -1) -> None:
        if ids:
            self.basis["discounts"] = ids
        else:
            self.basis.pop("discounts", None)
        self._fill_discounts(current)
        self._edited()

    def _add_discount(self) -> None:
        if self.key not in self.cfg.get("payments", {}):
            return
        ids = self._attached()
        free = [(c, f"{c} — {n}") for c, n in self._discount_names().items() if c not in ids]
        if not free:
            self.show_error("Нет неприкреплённых скидок — заведите скидку в разделе «Скидки»", "discounts")
            return
        code = type(self).choose_discount(self, free)
        if code is None:
            return
        self._write_discounts(ids + [code], len(ids))

    def _remove_discount(self) -> None:
        r = self.discount_list.currentRow()
        ids = self._attached()
        if self.key not in self.cfg.get("payments", {}) or not 0 <= r < len(ids):
            return
        del ids[r]
        self._write_discounts(ids, min(r, len(ids) - 1))

    def _move_discount(self, step: int) -> None:
        r = self.discount_list.currentRow()
        ids = self._attached()
        to = r + step
        if self.key not in self.cfg.get("payments", {}) or not 0 <= r < len(ids) or not 0 <= to < len(ids):
            return
        ids[r], ids[to] = ids[to], ids[r]
        self._write_discounts(ids, to)

    @property
    def basis(self) -> dict:
        return self.cfg.get("payments", {}).get(self.key, {})

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self.show_basis(self.key)

    def show_basis(self, key: str) -> None:
        self.key = key
        self.page_id = f"payment:{key}"
        p = self.basis
        self._loading = True
        try:
            self.name.setText(key)
            self.short.setText(str(p.get("short", "")))
            self.code.setText(str(p.get("code", "")))
            set_combo(self.kind, p.get("kind", "cash"))
            self.fuel.setChecked(bool(p.get("fuel", True)))
            self.goods.setChecked(bool(p.get("goods", True)))
            self.default.setChecked(bool(p.get("default")))
            self.hidden.setChecked(bool(p.get("hidden")))
            self.blocked.setChecked(bool(p.get("blocked")))
            self.tech.setChecked(bool(p.get("tech")))
            set_combo(self.close_confirm, p.get("close_confirm", ""))
            wait = p.get("close_timeout")
            self.close_auto.setChecked(wait is not None)
            self.close_timeout.setValue(wait if isinstance(wait, int) else CLOSE_TIMEOUT)
            self.receipt.setChecked(bool(p.get("receipt", not p.get("tech"))))
            self.allow_no_receipt.setChecked(bool(p.get("allow_no_receipt", False)))
            self.postpay.setChecked(bool(p.get("postpay", False)))
            self._show_receipt_flags()
            self._fill_discounts()
        finally:
            self._loading = False

    def _show_receipt_flags(self) -> None:
        """У технологического отпуска чека нет — флажки чека скрыты."""
        tech = bool(self.basis.get("tech"))
        self.receipt.setHidden(tech)
        self.allow_no_receipt.setHidden(tech)
        waits = not tech and not self.basis.get("postpay")      # без ожидания оператора и срок не нужен
        self.close_auto.setEnabled(waits)
        self.close_timeout.setEnabled(waits and self.close_auto.isChecked())
        self.postpay.setEnabled(not tech)               # технологический отпуск — без постоплаты
        self.discount_group.setHidden(tech)

    def _edited(self) -> None:
        self.clear_error()
        self.changed.emit()

    def _set(self, field: str, value) -> None:
        if self._loading or self.key not in self.cfg.get("payments", {}):
            return
        self.basis[field] = value
        self._edited()

    def _write_close(self, *_args) -> None:
        if self._loading or self.key not in self.cfg.get("payments", {}):
            return
        value = self.close_confirm.currentData()
        if value:
            self.basis["close_confirm"] = value
        else:
            self.basis.pop("close_confirm", None)
        self._edited()

    def _write_timeout(self, *_args) -> None:
        if self._loading or self.key not in self.cfg.get("payments", {}):
            return
        if self.close_auto.isChecked():
            self.basis["close_timeout"] = self.close_timeout.value()
        else:
            self.basis.pop("close_timeout", None)
        self._show_receipt_flags()
        self._edited()

    def _rename(self) -> None:
        if self._loading or self.key not in self.cfg.get("payments", {}):
            return
        new = self.name.text().strip()
        if new == self.key:
            self.name.setText(new)
            return
        payments = self.cfg["payments"]
        problem = "Наименование не может быть пустым" if not new else (
            f"Основание «{new}» уже есть" if new in payments else "")
        if problem:
            self._loading = True
            self.name.setText(self.key)
            self._loading = False
            self.show_error(problem, "name")
            return
        renamed = {(new if n == self.key else n): p for n, p in payments.items()}    # порядок сохраняется
        payments.clear()
        payments.update(renamed)
        self.key = new
        self.page_id = f"payment:{new}"
        self._edited()
        window = self.window()
        if hasattr(window, "open_page"):
            window.open_page(self.page_id)

    def _sync_flags(self) -> None:
        p = self.basis
        self._loading = True
        try:
            self.default.setChecked(bool(p.get("default")))
            self.hidden.setChecked(bool(p.get("hidden")))
            self.blocked.setChecked(bool(p.get("blocked")))
            self.tech.setChecked(bool(p.get("tech")))
            self.postpay.setChecked(bool(p.get("postpay", False)))
            self._show_receipt_flags()
        finally:
            self._loading = False

    def _toggle_hidden(self, field: str, on: bool) -> None:
        """«Скрытое» / «Заблокировано»: основание по умолчанию и последнее доступное оператору скрыть нельзя."""
        payments = self.cfg.get("payments", {})
        if self._loading or self.key not in payments:
            return
        if on and self.basis.get("default"):
            self._sync_flags()
            self.show_error("Основание по умолчанию нельзя скрыть или заблокировать — сначала отметьте "
                            "«по умолчанию» у другого основания", field)
            return
        if on and not self.basis.get("tech") and not any(
                n != self.key and not p.get("tech") and not p.get("hidden") and not p.get("blocked")
                for n, p in payments.items()):
            self._sync_flags()
            self.show_error("Должно остаться хотя бы одно основание (кроме технологического отпуска), "
                            "доступное оператору", field)
            return
        if on:
            self.basis[field] = True
        else:
            self.basis.pop(field, None)
        self._edited()

    def _toggle_default(self, on: bool) -> None:
        if self._loading or self.key not in self.cfg.get("payments", {}):
            return
        if self.basis.get("tech"):
            self._sync_flags()
            self.show_error("Технологический отпуск не может быть основанием по умолчанию", "default")
            return
        if not on:
            self._sync_flags()
            self.show_error("Должно быть одно основание по умолчанию — отметьте его у другого основания", "default")
            return
        if self.basis.get("hidden") or self.basis.get("blocked"):
            self._sync_flags()
            self.show_error("Скрытое или заблокированное основание не может быть основанием по умолчанию", "default")
            return
        for name, p in self.cfg["payments"].items():
            if name != self.key:
                p.pop("default", None)
        self.basis["default"] = True
        self._sync_flags()
        self._edited()

    def _toggle_tech(self, on: bool) -> None:
        if self._loading or self.key not in self.cfg.get("payments", {}):
            return
        if not on:
            self._sync_flags()
            self.show_error("Технологический отпуск должен остаться у одного основания — отметьте его у другого",
                            "tech")
            return
        payments = self.cfg["payments"]
        for name, p in payments.items():
            if name != self.key:
                p.pop("tech", None)
        was_default = bool(self.basis.pop("default", None))
        self.basis["tech"] = True
        self.basis["postpay"] = False
        if was_default:                              # «по умолчанию» переходит к первому подходящему основанию
            heir = next((p for n, p in payments.items() if n != self.key and not p.get("tech")), None)
            if heir is not None:
                heir["default"] = True
        self.basis.pop("discounts", None)            # к технологическому отпуску скидки не применяются
        self._sync_flags()
        self._fill_discounts()
        self._edited()


def _choose_discount(parent, items: list[tuple[int, str]]) -> int | None:
    """Выбор скидки для основания из неприкреплённых; None — отмена."""
    labels = [text for _code, text in items]
    text, ok = QInputDialog.getItem(parent, "Скидки", "Прикрепить скидку", labels, 0, False)
    return items[labels.index(text)][0] if ok and text in labels else None


class PaymentsPage(_Guarded):
    COLUMNS = ["№", "Наименование", "Сокращение", "Тип", "Состояние"]

    def __init__(self, page_id: str = "payments", parent=None):
        super().__init__(page_id, "Основания оплаты", parent)
        self.stack = QStackedWidget()
        self.body.addWidget(self.stack, 1)
        overview = QWidget()
        lay = QVBoxLayout(overview)
        lay.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.cellDoubleClicked.connect(self._open_row)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_button = QPushButton("Добавить")
        self.delete_button = QPushButton("Удалить")
        self.up_button = QPushButton("Выше")
        self.down_button = QPushButton("Ниже")
        row.addWidget(self.add_button)
        row.addWidget(self.delete_button)
        row.addWidget(self.up_button)
        row.addWidget(self.down_button)
        row.addWidget(QLabel("Порядок — как основания видит оператор. Двойной щелчок или узел в дереве — карточка"))
        row.addStretch(1)
        lay.addLayout(row)
        self.stack.addWidget(overview)
        self.card = PaymentCard()
        self.card.changed.connect(self._card_changed)
        self.stack.addWidget(self.card)
        self.add_button.clicked.connect(self._add)
        self.delete_button.clicked.connect(self._delete)
        self.up_button.clicked.connect(lambda: self._move(-1))
        self.down_button.clicked.connect(lambda: self._move(1))

    def tree_children(self) -> list[tuple[str, str]]:
        return [(f"payment:{name}", name) for name in self.cfg.get("payments") or {}]

    def show_overview(self) -> None:
        self.stack.setCurrentIndex(0)
        self._fill()

    def select_child(self, child_id: str) -> None:
        key = child_id.split(":", 1)[1]
        if key in self.cfg.get("payments", {}):
            self.card.show_basis(key)
            self.stack.setCurrentWidget(self.card)
            self.clear_error()

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self.card.cfg = cfg
        if self.stack.currentWidget() is self.card and self.card.key in cfg.get("payments", {}):
            self.card.show_basis(self.card.key)
        else:
            self.stack.setCurrentIndex(0)
        self._fill()

    def _fill(self) -> None:
        self.table.setRowCount(0)
        kinds = dict(KINDS)
        for n, (name, p) in enumerate(self.cfg.get("payments", {}).items(), 1):
            r = self.table.rowCount()
            self.table.insertRow(r)
            state = "заблокировано" if p.get("blocked") else "скрыто" if p.get("hidden") else ""
            for col, text in enumerate([str(n), name, str(p.get("short", "")), kinds.get(p.get("kind"), ""), state]):
                self.table.setItem(r, col, QTableWidgetItem(text))

    def _card_changed(self) -> None:
        self._fill()
        self.changed.emit()

    def _selected_name(self) -> str | None:
        r = self.table.currentRow()
        item = self.table.item(r, 1) if r >= 0 else None
        return item.text() if item else None

    def _open_row(self, r: int, _c: int) -> None:
        item = self.table.item(r, 1)
        window = self.window()
        if item is not None and hasattr(window, "open_page"):
            window.open_page(f"payment:{item.text()}")

    def _add(self) -> None:
        payments = self.cfg.setdefault("payments", {})
        n = 1
        while f"Новое основание {n}" in payments:
            n += 1
        new = {"short": "", "code": "", "kind": "cash", "fuel": True, "goods": True}
        names = list(payments)
        at = len(names)
        if names and payments[names[-1]].get("tech"):        # технологический отпуск остаётся последним
            at -= 1
        names.insert(at, f"Новое основание {n}")
        payments[f"Новое основание {n}"] = new
        self._reorder(names)
        self._fill()
        self.table.selectRow(at)
        self.clear_error()
        self.changed.emit()

    def _reorder(self, names: list[str]) -> None:
        payments = self.cfg["payments"]
        ordered = {n: payments[n] for n in names}
        payments.clear()
        payments.update(ordered)

    def _move(self, step: int) -> None:
        """«Выше» / «Ниже»: основание меняется местом с соседом (так их видит оператор)."""
        name = self._selected_name()
        names = list(self.cfg.get("payments", {}))
        if name not in names:
            return
        i = names.index(name)
        j = i + step
        if not 0 <= j < len(names):
            return
        names[i], names[j] = names[j], names[i]
        self._reorder(names)
        self._fill()
        self.table.selectRow(j)
        self.clear_error()
        self.changed.emit()

    def _delete(self) -> None:
        name = self._selected_name()
        payments = self.cfg.get("payments", {})
        if name is None or name not in payments:
            return
        basis = payments[name]
        if basis.get("tech"):
            self.show_error("Технологический отпуск удалить нельзя")
            return
        rest = [n for n, p in payments.items() if n != name and not p.get("tech")]
        if not rest:
            self.show_error("Должно остаться хотя бы одно основание, кроме технологического отпуска")
            return
        del payments[name]
        if basis.get("default"):                     # «по умолчанию» переходит к первому оставшемуся
            payments[rest[0]]["default"] = True
        self.stack.setCurrentIndex(0)
        self._fill()
        self.clear_error()
        self.changed.emit()


def create_pages() -> list[Page]:
    return [ControlPage(), RequisitesPage(), PaymentsPage()]
