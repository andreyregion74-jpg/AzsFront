"""Страница «Администратор» главного меню: пользователи (список, карточка, удаление) и журнал пользователей."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QDateEdit, QFileDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem,
                               QMessageBox, QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from .. import exchlog, updater
from ..appdir import ROOT as APP_ROOT
from ..users.model import EVENT_TITLES, UserError
from ..users.rights import KINDS, can_edit, effective
from ..version import VERSION, full_version
from . import theme
from .settings.common import bold_font, error_red, header_label
from .userdialog import edit_user


def ask_yes(parent, text: str) -> bool:
    box = QMessageBox(QMessageBox.Question, "Администратор", text, QMessageBox.Yes | QMessageBox.No, parent)
    box.button(QMessageBox.Yes).setText("ДА")
    box.button(QMessageBox.No).setText("НЕТ")
    return box.exec() == QMessageBox.Yes


def _table(cols: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.horizontalHeader().setStretchLastSection(True)
    return t


class AdminPage(QWidget):
    back = Signal()
    SECTIONS = [("users", "Пользователи"), ("user_log", "Журнал пользователей"), ("update", "Обновление")]
    PAGE_OF = {"users": 0, "user_log": 1, "update": 2}
    USER_COLS = ["ФИО", "Тип", "ИНН"]
    EVENT_COLS = ["Время", "Кто", "Событие", "Подробности"]

    edit_user = staticmethod(edit_user)
    ask_yes = staticmethod(ask_yes)

    def __init__(self, menu):
        super().__init__()
        self.menu = menu
        self.setFocusPolicy(Qt.StrongFocus)
        self.sections = QListWidget()
        self.sections.setFixedWidth(theme.px(260))
        self.pages = QStackedWidget()

        # --- пользователи ---
        self.table = _table(self.USER_COLS)
        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color: {error_red()}; padding: 4px 8px;")     # как на страницах настроек
        self.error_label.setFont(bold_font())
        self.error_label.setWordWrap(True)
        self.btn_add, self.btn_edit = QPushButton("Добавить"), QPushButton("Изменить")
        self.btn_delete = QPushButton("Удалить")
        row = QHBoxLayout()
        for b in (self.btn_add, self.btn_edit, self.btn_delete):
            b.setMinimumHeight(theme.min_button())
            row.addWidget(b)
        row.addStretch(1)
        users = self._page("Пользователи")
        users.body.addWidget(self.table, 1)
        users.body.addWidget(self.error_label)
        users.body.addLayout(row)

        # --- журнал ---
        self.since, self.till = QDateEdit(QDate.currentDate()), QDateEdit(QDate.currentDate())
        for d in (self.since, self.till):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd.MM.yyyy")
        self.btn_show = QPushButton("Показать")
        self.btn_show.setMinimumHeight(theme.min_button())
        self.events = _table(self.EVENT_COLS)
        top = QHBoxLayout()
        top.addWidget(QLabel("С"))
        top.addWidget(self.since)
        top.addWidget(QLabel("по"))
        top.addWidget(self.till)
        top.addWidget(self.btn_show)
        top.addStretch(1)
        log = self._page("Журнал пользователей")
        log.body.addLayout(top)
        log.body.addWidget(self.events, 1)

        self.pages.addWidget(users)
        self.pages.addWidget(log)
        self.pages.addWidget(self._build_update())
        self.btn_back = QPushButton("Назад")
        self.btn_back.setMinimumHeight(theme.min_button())
        left = QVBoxLayout()
        left.setSpacing(0)
        left.addWidget(header_label("Разделы"))
        left.addWidget(self.sections, 1)
        columns = QHBoxLayout()
        columns.addLayout(left)
        columns.addWidget(self.pages, 1)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(self.btn_back)
        outer = QVBoxLayout(self)
        outer.addLayout(columns, 1)
        outer.addLayout(bottom)
        theme.bold_buttons(self)

        self.sections.currentRowChanged.connect(self._section_changed)
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.btn_add.clicked.connect(self.add)
        self.btn_edit.clicked.connect(self.edit)
        self.btn_delete.clicked.connect(self.delete)
        self.btn_show.clicked.connect(self.show_events)
        self.btn_back.clicked.connect(self.back.emit)

    @staticmethod
    def _page(title: str) -> QWidget:
        """Страница справа: полоса-заголовок, как на страницах «Параметров системы»; содержимое — в `.body`."""
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(header_label(title))
        content = QWidget()
        page.body = QVBoxLayout(content)
        page.body.setContentsMargins(12, 8, 12, 8)
        outer.addWidget(content, 1)
        return page

    @property
    def session(self):
        return self.menu.session

    # ---------- разделы ----------

    def show_main(self) -> None:
        """Пункты по правам вошедшего (они могли измениться), первый — открыт."""
        s = self.session
        self.sections.blockSignals(True)
        self.sections.clear()
        for key, title in self.SECTIONS:
            if s is not None and s.can(key):
                it = QListWidgetItem(title)
                it.setData(Qt.UserRole, key)
                self.sections.addItem(it)
        self.sections.blockSignals(False)
        self.error_label.setText("")
        if self.sections.count():
            self.sections.setCurrentRow(0)
            self._section_changed(0)
        self.reload()

    def _section_changed(self, row: int) -> None:
        it = self.sections.item(row)
        if it is None:
            return
        key = it.data(Qt.UserRole)
        self.pages.setCurrentIndex(self.PAGE_OF.get(key, 0))
        if key == "users":
            self.reload()
        elif key == "update":
            self.show_update()
        else:
            self.show_events()

    # ---------- пользователи ----------

    def reload(self) -> None:
        s = self.session
        user = s.user if s else None
        self.table.setRowCount(0)
        can = user is not None and s.can("users")
        for b in (self.btn_add, self.btn_edit, self.btn_delete):
            b.setEnabled(can)
        if not can:
            return
        er = effective(user.kind, user.rights)
        try:
            found = [u for u in s.store.active() if can_edit(user.kind, er, u.kind)]
        except Exception as e:  # noqa: BLE001
            self.error_label.setText(f"Ошибка базы: {e}")
            return
        for u in found:
            r = self.table.rowCount()
            self.table.insertRow(r)
            for c, text in enumerate((u.full_name, KINDS.get(u.kind, u.kind), u.inn)):
                it = QTableWidgetItem(text)
                it.setData(Qt.UserRole, u.id)
                self.table.setItem(r, c, it)
        self.table.resizeColumnsToContents()

    def _selected(self):
        row = self.table.currentRow()
        it = self.table.item(row, 0) if row >= 0 else None
        if it is None:
            return None
        return self.session.store.get(int(it.data(Qt.UserRole)))

    def add(self) -> None:
        self.error_label.setText("")
        type(self).edit_user(self, self.session, None)
        self.reload()

    def edit(self) -> None:
        self.error_label.setText("")
        user = self._selected()
        if user is None:
            return
        type(self).edit_user(self, self.session, user)
        self.reload()

    def delete(self) -> None:
        self.error_label.setText("")
        user = self._selected()
        if user is None:
            return
        if not type(self).ask_yes(self, f"Удалить пользователя {user.full_name}?"):
            return
        try:
            self.session.store.delete(self.session.user, user.id)
        except UserError as e:
            self.error_label.setText(str(e))
        except Exception as e:  # noqa: BLE001
            self.error_label.setText(f"Ошибка базы: {e}")
        self.reload()

    # ---------- журнал ----------

    def show_events(self) -> None:
        self.events.setRowCount(0)
        s = self.session
        if s is None or not s.can("user_log"):
            return
        since = self.since.date().toString("yyyy-MM-dd") + "T00:00:00"
        till = self.till.date().toString("yyyy-MM-dd") + "T23:59:59"
        try:
            found = s.store.events(since, till)
        except Exception as e:  # noqa: BLE001
            self.error_label.setText(f"Ошибка базы: {e}")
            return
        for ev in found:
            r = self.events.rowCount()
            self.events.insertRow(r)
            try:
                at = datetime.fromisoformat(ev.at).strftime("%d.%m.%Y %H:%M:%S")
            except ValueError:
                at = ev.at
            for c, text in enumerate((at, ev.who, EVENT_TITLES.get(ev.event, ev.event), ev.details)):
                self.events.setItem(r, c, QTableWidgetItem(text))
        self.events.resizeColumnsToContents()

    # ---------- обновление ----------

    choose_package = staticmethod(lambda parent, start: QFileDialog.getOpenFileName(
        parent, "Пакет обновления", start, "Пакет обновления AzsFront (*.update.zip);;Все файлы (*)")[0])
    # (родитель, с чего начать) -> путь к пакету; пустая строка — отмена (в тестах подменяется)
    inform = staticmethod(lambda parent, text: QMessageBox.information(parent, "Обновление", text))
    warn = staticmethod(lambda parent, text: QMessageBox.warning(parent, "Обновление", text))

    def _build_update(self) -> QWidget:
        page = self._page("Обновление программы")
        self.version_text = QLabel("")
        self.version_text.setFont(bold_font())
        self.versions_text = QLabel("")
        self.versions_text.setWordWrap(True)
        self.update_status = QLabel("")
        self.update_status.setWordWrap(True)
        self.btn_update = QPushButton("Обновить из файла…")
        self.btn_restart = QPushButton("Перезапустить сейчас")
        for b in (self.btn_update, self.btn_restart):
            b.setMinimumHeight(theme.min_button())
        self.btn_restart.setVisible(False)
        row = QHBoxLayout()
        row.addWidget(self.btn_update)
        row.addWidget(self.btn_restart)
        row.addStretch(1)
        page.body.addWidget(self.version_text)
        page.body.addWidget(self.versions_text)
        page.body.addSpacing(12)
        page.body.addLayout(row)
        page.body.addWidget(self.update_status)
        page.body.addStretch(1)
        self.btn_update.clicked.connect(self.install_from_file)
        self.btn_restart.clicked.connect(self.restart)
        return page

    @property
    def root(self):
        return getattr(self.menu, "app_root", None) or APP_ROOT

    def show_update(self) -> None:
        """Какая версия стоит, какие лежат рядом для отката; «Обновить из файла» — только в установленной программе."""
        self.version_text.setText(f"Версия программы: {full_version()}")
        installed = updater.is_installed(self.root)
        if installed:
            have = updater.installed_versions(self.root)
            now = updater.current_version(self.root)
            previous = updater.read_pointer(self.root, updater.PREVIOUS)
            lines = [f"Установленные версии: {', '.join(have)}", f"Запускается: {now}"]
            if previous:
                lines.append(f"Прежняя (для отката): {previous}")
            if updater.pending_version(self.root):
                lines.append(f"Версия {updater.pending_version(self.root)} ещё не проверена временем работы")
            self.versions_text.setText("\n".join(lines))
        else:
            self.versions_text.setText("Программа запущена не через AzsFront.exe (из исходников или старой раскладкой): "
                                       "обновление из файла недоступно. Переустановите программу из пакета "
                                       "AzsFront-<версия>-install.zip.")
        self.btn_update.setEnabled(installed and self.session is not None and self.session.can("update"))

    def install_from_file(self) -> None:
        """Выбрать пакет, проверить подпись и условия, поставить рядом со старой версией; запуск — после перезапуска."""
        self.update_status.setText("")
        if self.session is None or not self.session.can("update"):
            return
        blockers = self.menu._apply_blockers() if hasattr(self.menu, "_apply_blockers") else []
        if self.menu.shift.is_open:
            blockers = ["смена открыта — закройте смену", *blockers]
        if blockers:
            self.warn(self, "Сейчас обновлять нельзя:\n\n" + "\n".join(f"• {b}" for b in blockers))
            return
        path = self.choose_package(self, str(self.root))
        if not path:
            return
        try:
            manifest = updater.read_manifest(path)
        except updater.UpdateError as e:
            self.update_status.setText(f"Пакет не принят: {e}")
            return
        mine = updater.parse_version(VERSION)
        theirs = updater.parse_version(manifest.version)
        if theirs > mine:
            question = f"Установить версию {manifest.version} (сейчас {VERSION})?"
        else:
            question = (f"Версия {manifest.version} не новее установленной ({VERSION}). Всё равно установить? "
                        "Так можно вернуться на прежнюю версию.")
        if manifest.notes:
            question += f"\n\nЧто нового:\n{manifest.notes}"
        if not self.ask_yes(self, question):
            return
        self.menu.backup_now(f"обновление до {manifest.version}")
        try:
            result = updater.install(self.root, path)
        except updater.UpdateError as e:
            self.update_status.setText(f"Не установлено: {e}")
            return
        details = f"{VERSION} → {result.version}"
        exchlog.log("ПРОГРАММА", f"установлена версия {details}")
        try:
            self.session.store.log(self.session.user, "Обновление программы", details)
        except Exception:  # noqa: BLE001 — запись в журнал не отменяет уже сделанную установку
            pass
        self.update_status.setText(f"Версия {result.version} установлена. Запустится после перезапуска программы.")
        self.btn_restart.setVisible(True)
        self.show_update()

    def restart(self) -> None:
        if hasattr(self.menu, "restart_after_update"):
            self.menu.restart_after_update()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key_Escape:
            self.back.emit()
            return
        super().keyPressEvent(e)
