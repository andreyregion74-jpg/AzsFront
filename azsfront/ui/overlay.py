"""Второе окно: во весь экран поверх рабочего места, сверху остаётся сжатая полоса постов."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .posts import COMPACT_ROW_HEIGHT, PostList
from .theme import base_font, bold_buttons, px


class Overlay(QWidget):
    closed = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("overlay")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.body: QWidget | None = None
        self.strip = PostList(compact=True)
        self.strip_box = QGroupBox("ТРК")                # полоса постов — отдельным подписанным блоком
        box = QVBoxLayout(self.strip_box)
        box.setContentsMargins(4, 2, 4, 2)
        box.addWidget(self.strip)
        self.title = QLabel()
        self.back = QPushButton("Назад")
        self.back.clicked.connect(self.close_overlay)
        head = QHBoxLayout()
        head.addWidget(self.back)
        head.addWidget(self.title, 1)
        self.holder = QVBoxLayout()
        root = QVBoxLayout(self)
        root.addWidget(self.strip_box)
        root.addLayout(head)
        root.addLayout(self.holder, 1)
        self.relook()
        self.hide()

    def relook(self) -> None:
        self.strip.setFixedHeight(px(COMPACT_ROW_HEIGHT) + 14)
        self.strip.relook()
        self.strip_box.setFont(base_font())
        f = base_font()
        f.setPixelSize(px(18))
        f.setBold(True)
        self.title.setFont(f)
        self.back.setFont(base_font())
        bold_buttons(self)

    def open(self, title: str, body: QWidget) -> None:
        """Показать страницу; уже открытая заменяется (второй оверлей не создаётся)."""
        self._drop_body()
        self.title.setText(title)
        self.body = body
        self.holder.addWidget(body)
        bold_buttons(body)
        self.fit()
        self.show()
        self.raise_()
        self.setFocus()

    def fit(self) -> None:
        """Во всё рабочее место, но не ниже края экрана: рабочее место бывает выше экрана (низкий монитор)."""
        host = self.parentWidget()
        r = host.rect()
        top = host.mapToGlobal(QPoint(0, 0)).y()
        r.setHeight(max(1, min(r.height(), host.screen().geometry().bottom() + 1 - top)))
        self.setGeometry(r)

    def _drop_body(self) -> None:
        body, self.body = self.body, None
        if body is None:
            return
        try:
            closing = getattr(body, "on_close", None)
            if closing is not None:
                closing()
        finally:                                    # страница убирается при любой ошибке сохранения
            self.holder.removeWidget(body)
            body.setParent(None)
            body.deleteLater()

    def close_overlay(self) -> None:
        self._drop_body()
        self.hide()
        self.closed.emit()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key_Escape:
            self.close_overlay()
        e.accept()                                  # остальные клавиши не уходят на рабочее место (Пробел и т.п.)
