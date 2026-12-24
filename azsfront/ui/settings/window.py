"""Окно «Параметры системы»: слева дерево «Категории», справа страницы. Оболочка — страницы регистрируются позже."""

from __future__ import annotations

import copy
import json
import os  # noqa: F401 — тесты подменяют os.replace через этот модуль
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton, QStackedWidget,
                               QTableWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from ...stationcfg import check, migrate, write_config
from .. import theme
from .common import GreyPage, Page, grey_text, header_label, tune_form, tune_table
from .pages_devices import create_pages as create_devices_pages
from .pages_discounts import create_pages as create_discounts_pages
from .pages_fuel import create_pages as create_fuel_pages
from .pages_general import create_pages
from .pages_cashin import create_pages as create_cashin_pages
from .pages_kassa import create_pages as create_kassa_pages
from .pages_pumps import create_pages as create_pumps_pages

ID_ROLE = Qt.UserRole

# (id, текст, модуль для серого раздела или None — раздел рабочий)
TREE: list[tuple] = [
    ("control", "Управление", None),
    ("ui", "Интерфейс оператора", "Интерфейс"),
    ("requisites", "Реквизиты", None),
    ("devices", "Устройства", None),
    ("fuel", "Топливо", None),
    ("tanks", "Резервуары", None),
    ("pumps", "ТРК", None),
    ("schedules", "Расписания", "Расписания"),
    ("handlers", "Обработчики", "Касса"),
    ("payments", "Основания оплаты", None),
    ("discounts", "Скидки", None),
    ("shop", "Магазин", "Магазин"),
    ("reports", "Отчётность и учёт", "Смена"),
    ("critical", "Критические события", "Уведомления"),
    ("exchange", "Приём / передача", "Обмен с офисом"),
    ("dbadmin", "Администрирование БД", "Администрирование"),
]
CASHBOX_ID = "cashbox"          # дочерний узел «Касса» под «Устройствами» (страница pages_kassa)
CASHIN_ID = "cashin"            # и «Купюроприёмник» (pages_cashin)
# страница-владелец для id из `stationcfg.Problem.page`, когда узла нет в дереве
PREFIX_OWNER = {"pump": "pumps", "line": "devices", "gauge": "devices", "payment": "payments",
                "discount": "discounts"}


class SettingsWindow(QDialog):
    def __init__(self, parent, config: dict, path: Path, warnings: list[str] | None = None,
                 shift_open: bool = False, applied_fuels: set[str] | None = None, on_saved=None,
                 device_status=None, kassa_probe=None, cashin_check=None):
        """`warnings` — предупреждения перевода, сделанного до открытия окна (при запуске программы);
        показываются в жёлтой полосе вместе с предупреждениями собственного перевода.
        `shift_open` — смена открыта: цена топлива здесь только для чтения (меняется в «Смена → Цены ГСМ»);
        `applied_fuels` — марки применённого конфига (цена уже на ТРК; None — марки `config`), цена новой марки
        вводится и при открытой смене.
        `on_saved(cfg)` — «Сохранить» применяет настройки сразу и окно остаётся открытым (главное меню); без него
        окно после записи закрывается (`accept`).
        `device_status()` — связь работающих устройств (`devstatus.statuses`) для колонки «Связь» в «Устройствах».
        `kassa_probe` — (check, search) главного меню: проверка и поиск кассы с учётом работающей кассы и линий.
        `cashin_check()` — открыть «Проверку купюроприёмника»; вернуть текст, если нельзя."""
        super().__init__(parent)
        self.path = Path(path)
        self.cfg, own = migrate(config)
        self.migrate_warnings = [*(warnings or []), *own]
        self.on_saved = on_saved
        self.saved_live = False                     # хоть раз сохранено и применено, не закрывая окна
        self.shift_open = shift_open
        self._snapshot = self._dump()
        self.setWindowTitle("Параметры системы")
        self.setMinimumSize(1024, 768)
        self.setFont(theme.base_font())
        self.setStyleSheet(theme.build_qss())
        self.pages: dict[str, Page] = {}            # id страницы -> страница
        self._grey: dict[str, GreyPage] = {}
        self._building = False

        root = QVBoxLayout(self)
        self.warning_label = QLabel("\n".join(self.migrate_warnings))
        self.warning_label.setWordWrap(True)
        self.warning_label.setStyleSheet(
            f"background: {theme.tok('yellow_msg')[0]}; color: {theme.tok('yellow_msg')[1]}; padding: 4px 8px;")
        self.warning_label.setVisible(bool(self.migrate_warnings))
        root.addWidget(self.warning_label)

        row = QHBoxLayout()
        left = QVBoxLayout()
        left.setSpacing(0)
        left.addWidget(header_label("Категории"))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setFixedWidth(theme.px(260))
        self.tree.currentItemChanged.connect(self._on_current)
        left.addWidget(self.tree, 1)
        row.addLayout(left)
        self.stack = QStackedWidget()
        row.addWidget(self.stack, 1)
        root.addLayout(row, 1)

        buttons = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {grey_text()};")
        buttons.addWidget(self.status_label, 1)
        self.save_button = QPushButton("Сохранить")
        self.save_button.clicked.connect(self.save)
        self.close_button = QPushButton("Закрыть" if on_saved else "Отмена")
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.close_button)
        root.addLayout(buttons)

        for page in [*create_pages(), *create_discounts_pages(), *create_devices_pages(), *create_fuel_pages(),
                     *create_pumps_pages(), *create_kassa_pages(), *create_cashin_pages()]:
            self.register(page)
        if shift_open:
            if applied_fuels is None:
                applied_fuels = {f.get("name") for f in config.get("fuels") or []}
            self.pages["fuel"].lock_price(True, applied_fuels)
        if device_status is not None and "devices" in self.pages:
            self.pages["devices"].status_source = device_status
            self.pages["devices"].refresh_links()
        if kassa_probe is not None and CASHBOX_ID in self.pages:
            self.pages[CASHBOX_ID].probe_check, self.pages[CASHBOX_ID].probe_search = kassa_probe
        self.pages[CASHIN_ID].check_window = cashin_check
        for table in self.findChildren(QTableWidget):
            tune_table(table)
        for form in self.findChildren(QFormLayout):
            tune_form(form)
        self.open_page(TREE[0][0])
        theme.bold_buttons(self)

    # --- страницы -------------------------------------------------------------------------------
    def register(self, page: Page, parent_id: str | None = None) -> None:
        """Подключить страницу под id `page.page_id`; серая заглушка заменяется.

        `parent_id` — узел дерева, под которым страница показывается, если её id не из TREE."""
        old = self._grey.pop(page.page_id, None) or self.pages.get(page.page_id)
        if old is not None:
            self.stack.removeWidget(old)
            old.deleteLater()
        self.pages[page.page_id] = page
        self.stack.addWidget(page)
        page.load(self.cfg)
        page.changed.connect(lambda p=page: self._on_changed(p))
        self.rebuild_tree()

    def _on_changed(self, source: Page) -> None:
        self.rebuild_tree()
        for page in self.pages.values():
            if page is not source:
                page.load(self.cfg)

    def _page_for(self, page_id: str) -> Page:
        if page_id in self.pages:
            return self.pages[page_id]
        if page_id not in self._grey:
            title, module = next(((t[1], t[2]) for t in TREE if t[0] == page_id), (page_id, None))
            if page_id == CASHBOX_ID:
                title, module = "Касса", "Касса"
            grey = GreyPage(title, module or title, page_id)
            self._grey[page_id] = grey
            self.stack.addWidget(grey)
        return self._grey[page_id]

    def open_page(self, page_id: str) -> None:
        """Открыть страницу по id верхнего узла или дочернего узла (`pump:2`, `line:0`, …)."""
        item = self._find_item(page_id)
        if item is not None:
            self.tree.setCurrentItem(item)      # _on_current покажет страницу
        else:
            self._show(page_id)

    def _show(self, node_id: str) -> None:
        owner = self._owner(node_id)
        page = self._page_for(owner)
        self.stack.setCurrentWidget(page)
        if node_id != owner and hasattr(page, "select_child"):
            page.select_child(node_id)
        elif node_id == owner and hasattr(page, "show_overview"):
            page.show_overview()                # верхний узел: страница показывает общий вид, а не карточку

    def _owner(self, node_id: str) -> str:
        """Id страницы, на которой открывается узел: сам узел верхнего уровня или родитель дочернего."""
        item = self._find_item(node_id)
        if item is not None and item.parent() is not None:
            node = item.parent().data(0, ID_ROLE)
            return node_id if node_id in (CASHBOX_ID, CASHIN_ID) else node
        return PREFIX_OWNER.get(node_id.partition(":")[0], node_id) if ":" in node_id else node_id

    def _on_current(self, item: QTreeWidgetItem | None, _prev=None) -> None:
        if item is not None and not self._building:
            self._show(item.data(0, ID_ROLE))

    def _find_item(self, node_id: str) -> QTreeWidgetItem | None:
        return next((i for i in self._iter_items() if i.data(0, ID_ROLE) == node_id), None)

    def _iter_items(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            yield top
            for k in range(top.childCount()):
                yield top.child(k)

    # --- дерево ---------------------------------------------------------------------------------
    def _default_children(self, node_id: str) -> list[tuple[str, str]]:
        cfg = self.cfg
        if node_id == "devices":
            kids = [(f"line:{i}", ln.get("name") or f"Линия {i + 1}")
                    for i, ln in enumerate(cfg.get("lines") or [])]
            kids += [(f"gauge:{i}", g.get("name") or f"Уровнемер {i + 1}")
                     for i, g in enumerate(cfg.get("levelgauges") or [])]
            return kids
        if node_id == "pumps":
            return [(f"pump:{p['number']}", f"ТРК {p['number']}") for p in cfg.get("pumps") or []]
        if node_id == "payments":
            return [(f"payment:{name}", name) for name in cfg.get("payments") or {}]
        return []

    def _children_of(self, node_id: str) -> list[tuple[str, str]]:
        page = self.pages.get(node_id)
        if page is not None and hasattr(page, "tree_children"):
            return list(page.tree_children())
        return self._default_children(node_id)

    def rebuild_tree(self) -> None:
        cur = self.tree.currentItem()
        current = cur.data(0, ID_ROLE) if cur else None
        self._building = True
        try:
            self.tree.clear()
            for node_id, text, module in TREE:
                top = self._make_item(text, node_id, grey=module is not None and node_id not in self.pages)
                self.tree.addTopLevelItem(top)
                for child_id, child_text in self._children_of(node_id):
                    top.addChild(self._make_item(child_text, child_id, grey=False))
                if node_id == "devices" and (self.cfg.get("kassa") or {}).get("driver"):
                    top.addChild(self._make_item("Касса", CASHBOX_ID, grey=CASHBOX_ID not in self.pages))
                if node_id == "devices" and (self.cfg.get("cash_acceptor") or {}).get("driver"):
                    top.addChild(self._make_item("Купюроприёмник", CASHIN_ID, grey=CASHIN_ID not in self.pages))
                top.setExpanded(True)
            item = self._find_item(current) if current else None
            if item is not None:
                self.tree.setCurrentItem(item)
        finally:
            self._building = False

    @staticmethod
    def _make_item(text: str, node_id: str, grey: bool) -> QTreeWidgetItem:
        item = QTreeWidgetItem([text])
        item.setData(0, ID_ROLE, node_id)
        font = item.font(0)
        if grey:
            item.setForeground(0, QBrush(QColor(grey_text())))
        font.setBold(not grey)
        item.setFont(0, font)
        return item

    # --- завершение -----------------------------------------------------------------------------
    def _trim_texts(self) -> bool:
        """Обрезать пробелы в текстовых полях рабочей копии; True, если что-то изменилось."""
        cfg, changed = self.cfg, False

        def trim(d: dict, key: str) -> bool:
            v = d.get(key)
            if isinstance(v, str) and v != v.strip():
                d[key] = v.strip()
                return True
            return False

        for key in ("station", "station_no"):
            changed |= trim(cfg, key)
        for group, keys in (("lines", ("name", "port")), ("levelgauges", ("name", "port")),
                            ("legal_entities", ("name", "inn"))):
            for item in cfg.get(group) or []:
                for key in keys:
                    changed |= trim(item, key)
        return changed

    def ask_warnings(self, warnings: list[str]) -> bool:
        """Вопрос «Всё равно сохранить?» (в тестах подменяется)."""
        return QMessageBox.warning(self, "Проверьте настройки", "\n\n".join(warnings) + "\n\nВсё равно сохранить?",
                                   QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes

    def save(self) -> bool:
        """Проверить, показать первую ошибку на её странице и записать файл (с копией прежнего)."""
        if self._trim_texts():
            for page in self.pages.values():
                page.load(self.cfg)
            self.rebuild_tree()
        for page in self.pages.values():
            page.clear_error()
        errors, warns = check(self.cfg)
        if errors:
            first = errors[0]
            self.open_page(first.page)
            owner = self.pages.get(self._owner(first.page))
            if owner is not None:
                owner.show_error(first.text, first.field)
            return False
        if warns and not self.ask_warnings(warns):
            return False
        try:
            write_config(self.path, self.cfg)
        except OSError as e:
            QMessageBox.critical(self, "Не удалось сохранить",
                                 "Файл настроек не записан:\n" + str(self.path) + "\n\n" + str(e))
            return False
        self._snapshot = self._dump()
        if self.on_saved is None:
            self.accept()
            return True
        self.saved_live = True
        self.on_saved(copy.deepcopy(self.cfg))      # применить; правки в окне дальше не трогают рабочие настройки
        if self.shift_open:
            self.pages["fuel"].lock_price(True, {f.get("name") for f in self.cfg.get("fuels") or []})
        self.status_label.setText("Настройки сохранены и применены")
        return True

    def _dump(self) -> str:
        return json.dumps(self.cfg, ensure_ascii=False, sort_keys=True, default=str)

    def unsaved(self) -> bool:
        return self._dump() != self._snapshot

    def ask_discard(self) -> bool:
        """Вопрос «Закрыть без сохранения?» (в тестах подменяется)."""
        return QMessageBox.question(self, "Параметры системы", "Есть несохранённые изменения. Закрыть без "
                                    "сохранения?") == QMessageBox.Yes

    def reject(self) -> None:
        if self.on_saved is not None and self.unsaved() and not self.ask_discard():
            return
        if self.saved_live:
            self.done(QDialog.Accepted)             # что-то сохранено — для вызывающего окно «принято»
            return
        super().reject()

    def exec(self) -> int:
        self.showMaximized()
        return super().exec()
