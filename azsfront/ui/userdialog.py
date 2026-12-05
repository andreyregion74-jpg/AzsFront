"""Карточка пользователя: ФИО, тип, ИНН, пароль на кассе, права по группам."""

from __future__ import annotations

from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QVBoxLayout)

from ..users.model import User, UserData, UserError
from ..users.rights import ADMIN, BY_KEY, DEFAULTS, GROUPS, KINDS, OPERATOR, RIGHTS, effective, grantable
from ..users.session import Session
from . import theme

# пояснения к правам, которые в названии не помещаются (Right.title — короткое)
NOTES = {"users": "менеджер — только операторы", "settings": "вкл. градуировку", "composite": "нужен справочник"}


def _digits(parent) -> QRegularExpressionValidator:
    return QRegularExpressionValidator(QRegularExpression("^[0-9]*$"), parent)


def right_tip(key: str) -> str:
    """Подсказка флажка: пояснение и/или «Действует с модулем …» (право ещё без действия)."""
    parts = []
    if key in NOTES:
        parts.append(NOTES[key])
    module = BY_KEY[key].module
    if module:
        parts.append(f"Действует с модулем {module}")
    return "; ".join(parts)


class UserDialog(QDialog):
    def __init__(self, parent, session: Session, user: User | None):
        super().__init__(parent)
        self.session, self.user = session, user
        self.setWindowTitle("Пользователь")
        self.setModal(True)
        editor = session.user
        self.editor_admin = editor is not None and editor.kind == ADMIN
        self.grant = grantable(editor.kind, editor.rights) if editor else frozenset()

        self.full_name = QLineEdit()
        self.kind = QComboBox()
        for k, title in KINDS.items():
            if self.editor_admin or k == OPERATOR:      # не администратор заводит только операторов
                self.kind.addItem(title, k)
        self.inn = QLineEdit()
        self.inn.setMaxLength(12)
        self.inn.setValidator(_digits(self.inn))
        self.kassa_password = QLineEdit()
        self.kassa_password.setValidator(_digits(self.kassa_password))
        form = QFormLayout()
        form.addRow("ФИО", self.full_name)
        form.addRow("Тип", self.kind)
        form.addRow("ИНН", self.inn)
        form.addRow("Пароль на кассе", self.kassa_password)
        self.password = self.repeat = None
        if user is None:
            self.password, self.repeat = QLineEdit(), QLineEdit()
            for e in (self.password, self.repeat):
                e.setEchoMode(QLineEdit.Password)
                e.setValidator(_digits(e))
            form.addRow("Пароль", self.password)
            form.addRow("Повтор пароля", self.repeat)

        self.checks: dict[str, QCheckBox] = {}
        grid = QGridLayout()
        for i, group in enumerate(GROUPS):
            box = QGroupBox(group)
            col = QVBoxLayout(box)
            for r in RIGHTS:
                if r.group != group:
                    continue
                c = QCheckBox(r.title)
                c.setToolTip(right_tip(r.key))
                self.checks[r.key] = c
                col.addWidget(c)
            grid.addWidget(box, i // 2, i % 2)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color: {theme.tok('red_msg')[0]};")
        self.error_label.setWordWrap(True)
        self.btn_ok, self.btn_cancel = QPushButton("СОХРАНИТЬ"), QPushButton("ОТМЕНА")
        for b in (self.btn_ok, self.btn_cancel):
            b.setMinimumHeight(theme.min_button())
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.btn_ok)
        row.addWidget(self.btn_cancel)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addLayout(grid)
        lay.addWidget(self.error_label)
        lay.addLayout(row)

        if user is not None:
            self.full_name.setText(user.full_name)
            self.inn.setText(user.inn)
            self.kassa_password.setText(user.kassa_password)
            idx = self.kind.findData(user.kind)
            if idx < 0:
                self.kind.addItem(KINDS.get(user.kind, user.kind), user.kind)
                idx = self.kind.count() - 1
            self.kind.setCurrentIndex(idx)
            self._apply_rights(effective(user.kind, user.rights))
        else:
            self._apply_rights(DEFAULTS[self.kind.currentData()] & self.grant if self.kind.count() else frozenset())
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.btn_ok.clicked.connect(self.save)
        self.btn_cancel.clicked.connect(self.reject)

    def _apply_rights(self, rights: frozenset[str]) -> None:
        admin = self.kind.currentData() == ADMIN
        for key, c in self.checks.items():
            c.setChecked(admin or key in rights)
            c.setEnabled(not admin and key in self.grant)       # права вне возможностей редактора — выключены

    def _kind_changed(self) -> None:
        kind = self.kind.currentData()
        self._apply_rights(DEFAULTS[kind] & self.grant if kind != ADMIN else frozenset())

    def data(self) -> UserData:
        kind = self.kind.currentData()
        rights = frozenset(k for k, c in self.checks.items() if c.isChecked())
        return UserData(self.full_name.text(), kind, rights,
                        self.inn.text(), self.kassa_password.text())

    def save(self) -> None:
        store, editor = self.session.store, self.session.user
        try:
            if self.user is None:
                store.add(editor, self.data(), self.password.text(), self.repeat.text())
            else:
                store.update(editor, self.user.id, self.data())
        except UserError as e:
            self.error_label.setText(str(e))
            return
        except Exception as e:  # noqa: BLE001
            self.error_label.setText(f"Ошибка базы: {e}")
            return
        self.accept()


def edit_user(parent, session: Session, user: User | None) -> bool:
    return UserDialog(parent, session, user).exec() == QDialog.Accepted
