"""Плитка «Ещё»: крупные кнопки вместо выпадающего меню; не поместились — страницы «Далее» / «Назад»."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import QPushButton, QStyle, QStyleOptionButton, QStylePainter, QWidget

from .theme import button_font, is_large, px, theme_name, tok

NEXT_TEXT = "Далее ▸"
BACK_TEXT = "◂ Назад"
MAX_COLS = 3


def paginate(total: int, capacity: int) -> list[tuple[int, int]]:
    """Страницы плитки как диапазоны пунктов. Со второй страницы первая ячейка — «Назад», пока есть продолжение —
    последняя «Далее»; пункты без повторов и пропусков."""
    capacity = max(capacity, 3)
    pages: list[tuple[int, int]] = []
    i = 0
    while True:
        slots = capacity - (1 if pages else 0)
        if total - i <= slots:
            pages.append((i, total))
            return pages
        slots -= 1
        pages.append((i, i + slots))
        i += slots


class TileButton(QPushButton):
    """Крупная кнопка плитки: текст переносится по словам, а не обрезается."""

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QStylePainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        p.drawControl(QStyle.CE_PushButton, opt)
        if not self.isEnabled():
            key = "btn_dis_text"
        elif self.isChecked():
            key = "btn_sel_text"
        else:
            key = "btn_text"
        p.setPen(QColor(tok(key)))
        rect = self.rect().adjusted(px(8), px(2), -px(8), -px(2))
        flags = int(Qt.AlignCenter | Qt.TextWordWrap)
        f = QFont(self.font())
        while f.pixelSize() > px(11) and QFontMetrics(f).boundingRect(rect, flags, self.text()).height() > rect.height():
            f.setPixelSize(f.pixelSize() - 1)            # длинная подпись не обрезается: шрифт чуть меньше
        p.setFont(f)
        p.drawText(rect, flags, self.text())


class MoreTiles(QWidget):
    item_chosen = Signal(str)                    # название пункта страницы / внешней программы
    look_changed = Signal(str, bool)             # (тема, крупный шрифт)

    def __init__(self, names: list[str], parent: QWidget | None = None):
        super().__init__(parent)
        self.page = 0
        self.items: dict[str, QPushButton] = {}
        for n in names:
            b = self._button(n)
            b.clicked.connect(lambda _=False, n=n: self.item_chosen.emit(n))
            self.items[n] = b
        self.btn_large = self._button("Крупный шрифт", checkable=True)
        self.btn_light = self._button("Тема: светлая", checkable=True)
        self.btn_dark = self._button("Тема: тёмная", checkable=True)
        self.btn_bold = self._button("Тема: жирный текст", checkable=True)
        self.btn_large.clicked.connect(lambda c: self.look_changed.emit(theme_name(), bool(c)))
        self.btn_light.clicked.connect(lambda: self.look_changed.emit("light", is_large()))
        self.btn_dark.clicked.connect(lambda: self.look_changed.emit("dark", is_large()))
        self.btn_bold.clicked.connect(lambda: self.look_changed.emit("bold", is_large()))
        self.btn_next = self._button(NEXT_TEXT)
        self.btn_back = self._button(BACK_TEXT)
        self.btn_next.clicked.connect(lambda: self.go(self.page + 1))
        self.btn_back.clicked.connect(lambda: self.go(self.page - 1))
        self._shown: list[QPushButton] = []
        self.relook()

    def _button(self, text: str, checkable: bool = False) -> TileButton:
        b = TileButton(text, self)
        b.setCheckable(checkable)
        b.setFocusPolicy(Qt.NoFocus)             # клавиши получает рабочее место
        b.setStyleSheet("QPushButton { min-height: 0; padding: 2px 8px; }")      # высоту задаёт плитка
        b.hide()
        return b

    def all_buttons(self) -> list[QPushButton]:
        return [*self.items.values(), self.btn_large, self.btn_light, self.btn_dark, self.btn_bold]

    def visible_buttons(self) -> list[QPushButton]:
        """Кнопки текущей страницы в порядке расположения (включая «Назад» / «Далее»)."""
        return list(self._shown)

    def go(self, page: int) -> None:
        self.page = page
        self._layout()

    def sync_look(self) -> None:
        self.btn_large.setChecked(is_large())
        self.btn_light.setChecked(theme_name() == "light")
        self.btn_dark.setChecked(theme_name() == "dark")
        self.btn_bold.setChecked(theme_name() == "bold")

    def relook(self) -> None:
        """После смены темы / размера шрифта: шрифты, отметки, раскладка."""
        for b in (*self.all_buttons(), self.btn_next, self.btn_back):
            b.setFont(button_font())
        self.sync_look()
        self._layout()

    def _need(self) -> int:
        """Ширина самого длинного слова с полями: уже — слово не поместится в кнопку."""
        fm = QFontMetrics(button_font())
        words = [w for b in self.all_buttons() for w in b.text().split()]
        return max(fm.horizontalAdvance(w) for w in words) + px(28)

    def _row_height(self) -> int:
        """Минимальная высота кнопки плитки: при крупном шрифте — ниже, чтобы на странице было больше пунктов."""
        return px(30) + 8 if is_large() else 40

    def minimumSizeHint(self):  # noqa: N802
        return QSize(0, self._row_height())          # одна строка плиток; больше — только если место есть

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._layout()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._layout()

    def _layout(self) -> None:
        for b in (*self.all_buttons(), self.btn_next, self.btn_back):
            b.hide()
        self._shown = []
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        gap = px(6)
        cols = MAX_COLS if (w - gap * (MAX_COLS - 1)) // MAX_COLS >= self._need() else 2
        cw = (w - gap * (cols - 1)) // cols
        bh_min = self._row_height()
        rows = max(1, (h + gap) // (bh_min + gap))
        if rows * cols < 3:                              # «Назад», пункт и «Далее» должны уместиться
            cols = 3
            cw = (w - gap * (cols - 1)) // cols
        rh = (h - gap * (rows - 1)) // rows
        entries = self.all_buttons()
        pages = paginate(len(entries), rows * cols)
        self.page = max(0, min(self.page, len(pages) - 1))
        lo, hi = pages[self.page]
        cells = ([self.btn_back] if self.page > 0 else []) + entries[lo:hi] + \
                ([self.btn_next] if self.page < len(pages) - 1 else [])
        for i, b in enumerate(cells):
            r, c = divmod(i, cols)
            b.setGeometry(QRect(c * (cw + gap), r * (rh + gap), cw, rh))
            b.show()
        self._shown = cells
