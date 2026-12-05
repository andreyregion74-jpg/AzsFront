"""Окно входа «Регистрация пользователя»: пользователь (список), пароль (только цифры), «Принять» / «Отмена».

У окна нет кнопок «Закрыть» и «Свернуть» (Alt+F4 не закрывает): выйти — только «Принять» или «Отмена» (Esc)."""

from __future__ import annotations

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout)

from ..users.session import Session
from . import theme

WINDOW_FLAGS = Qt.Dialog | Qt.CustomizeWindowHint | Qt.WindowTitleHint      # заголовок без кнопок


class LoginDialog(QDialog):
    """Выбор пользователя и пароль. Подклассы меняют заголовок, кнопку и начальный выбор (`start_id`)."""

    TITLE, OK_TEXT = "Регистрация пользователя", "ПРИНЯТЬ"

    def __init__(self, parent, session: Session):
        super().__init__(parent, WINDOW_FLAGS)
        self.session = session
        self.setWindowTitle(self.TITLE)
        self.setModal(True)
        self.setMinimumWidth(theme.px(480))
        bold = theme.base_font()
        bold.setBold(True)

        panel = QFrame()
        panel.setObjectName("loginPanel")
        panel.setStyleSheet(f"QFrame#loginPanel{{background:{theme.tok('bar')};border:1px solid "
                            f"{theme.tok('border_soft')};border-radius:3px;}}")
        form = QFormLayout(panel)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setContentsMargins(theme.px(16), theme.px(14), theme.px(16), theme.px(14))
        form.setVerticalSpacing(theme.px(10))
        self.user = QComboBox()
        self.user.setFont(bold)
        self.user.setMinimumHeight(theme.px(34))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setValidator(QRegularExpressionValidator(QRegularExpression("^[0-9]*$"), self.password))
        self.password.setMinimumHeight(theme.px(30))
        for text, field in (("ПОЛЬЗОВАТЕЛЬ :", self.user), ("ПАРОЛЬ :", self.password)):
            label = QLabel(text)
            label.setFont(bold)
            label.setStyleSheet("background:transparent;border:none;")
            form.addRow(label, field)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color: {theme.tok('red_text')};")
        self.error_label.setWordWrap(True)
        row = QHBoxLayout()
        self.btn_ok = QPushButton(self.OK_TEXT)
        self.btn_ok.setDefault(True)
        self.btn_cancel = QPushButton("ОТМЕНА")
        for b in (self.btn_ok, self.btn_cancel):
            b.setFont(bold)
            b.setMinimumSize(theme.px(110), theme.px(44))
        row.addWidget(self.error_label, 1)
        row.addWidget(self.btn_ok)
        row.addWidget(self.btn_cancel)
        lay = QVBoxLayout(self)
        lay.addWidget(panel)
        lay.addLayout(row)
        self.btn_ok.clicked.connect(self.try_login)
        self.btn_cancel.clicked.connect(self.reject)
        self.user.currentIndexChanged.connect(lambda _i: self.password.setFocus())

        try:
            users = self.session.store.active()
            last = self.start_id()
        except Exception as e:  # noqa: BLE001
            users, last = [], None
            self.error_label.setText(f"Ошибка базы: {e}")
        for u in users:
            self.user.addItem(u.full_name, u.id)
        if users:
            self.user.setCurrentIndex(next((i for i, u in enumerate(users) if u.id == last), 0))
        self.password.setFocus()

    def closeEvent(self, e) -> None:  # noqa: N802 — Alt+F4 и прочие «закрыть» окна: только кнопками
        e.ignore()

    def start_id(self) -> int | None:
        """Кто выбран при открытии окна: последний вошедший."""
        return self.session.store.last_login_id()

    def select_user(self, user_id: int) -> None:
        i = self.user.findData(user_id)
        if i >= 0:
            self.user.setCurrentIndex(i)

    def try_login(self) -> None:
        user_id = self.user.currentData()
        if user_id is None:
            return
        if not self.password.text():
            self.error_label.setText("Введите пароль")
            self.password.setFocus()
            return
        try:
            ok = self.session.login(int(user_id), self.password.text())
        except Exception as e:  # noqa: BLE001
            self.error_label.setText(f"Ошибка базы: {e}")
            self.password.clear()
            return
        if ok:
            self.accept()
            return
        self.error_label.setText("Неверный пароль")
        self.password.clear()
        self.password.setFocus()


def ask_login(parent, session: Session) -> bool:
    return LoginDialog(parent, session).exec() == QDialog.Accepted
