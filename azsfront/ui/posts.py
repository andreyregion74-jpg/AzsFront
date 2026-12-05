"""Список постов по макету: строка ТРК — плашка номера, топливо и заметка, литры/сумма, бейдж состояния.

Строка красится по своему состоянию (9 состояний спецификации, токены `trk-*`), выбранная — сплошной заливкой
выбранная — цвет состояния и рамка 3 px `accent` (номер не окрашивается). Строки делят высоту колонки поровну, прокрутки нет; строки «Магазин» в списке нет.
Полоса постов поверх второго окна (compact) — одна горизонтальная строка малых плашек."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from .postmodel import BADGES, PostColor, PostView, trk_state
from .theme import TRK_FILL, num_font, px, px_font, tok, trk_text

COMPACT_ROW_HEIGHT = 40       # базовые высоты; на экране — через px() (крупный шрифт)
MIN_ROW_HEIGHT = 30           # меньше строка не сжимается (10 постов в 1280×720)
ROW_HEIGHT = 56               # постоянная высота строки ТРК; ниже — только если все ТРК иначе не помещаются
NUM_SIZE = 34                 # плашка номера 34×34 (макет v7)
SHOP_STATE = "disabled"       # «0 Магазин»: продажа товаров в этой версии не подключена (макет v7 — «Отключена»)


def row_height_for(n_posts: int) -> int:
    """Нижняя граница высоты строки (строки постоянной высоты сжимаются до неё, чтобы не было прокрутки)."""
    return px(MIN_ROW_HEIGHT)


def fit_row_height(n_posts: int, room: int, spacing: int) -> int:
    """Высота строки ТРК: постоянная `ROW_HEIGHT`; не помещаются все — поровну, но не ниже `MIN_ROW_HEIGHT`."""
    if n_posts <= 0:
        return px(ROW_HEIGHT)
    share = (room - max(0, n_posts - 1) * spacing) // n_posts
    return max(px(MIN_ROW_HEIGHT), min(px(ROW_HEIGHT), share))


def _data_text(v: PostView) -> tuple[str, str]:
    """(литры, сумма) для правой колонки строки; нет данных — «—»."""
    liters = f"{v.liters} л" if v.liters else "—"
    amount = v.amount.removeprefix("= ").strip()
    return liters, (f"{amount} ₽" if amount else "—")


def note_text(v: PostView | None) -> str:
    """Заметка под топливом: заказ и пояснение состояния («заказ: 500 ₽ · ▲ ПИСТОЛЕТ СНЯТ»)."""
    if v is None:
        return ""
    parts = [f"заказ: {v.order}" if v.order else "", v.problem]
    return " · ".join(p for p in parts if p)


class PostRow(QFrame):
    clicked = Signal(int)
    double_clicked = Signal(int)

    def __init__(self, pump: int, compact: bool = False):
        super().__init__()
        self.pump = pump
        self.compact = compact
        self.setObjectName("row")
        self.setCursor(Qt.PointingHandCursor)
        self.num = QLabel(str(pump))
        self.num.setAlignment(Qt.AlignCenter)
        self.num.setObjectName("num")
        self.fuel = QLabel()
        self.order = QLabel()                       # текст заказа (в заметке; отдельно — для полосы и тестов)
        self.problem = QLabel()                     # заметка: заказ · пояснение состояния
        self.liters = QLabel()
        self.amount = QLabel()
        self.badge = QLabel()
        self.badge.setObjectName("badge")
        self.badge.setAlignment(Qt.AlignCenter)
        self._problem_full = ""
        self._order_full = ""
        self._fuel_full = ""
        for lb in (self.problem, self.order, self.fuel):   # длинный текст — многоточие, сетку не ломает
            lb.setMinimumWidth(1)
            lb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        for lb in (self.liters, self.amount):
            lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay = QHBoxLayout(self)
        if compact:                                 # полоса поверх второго окна: номер, топливо, литры
            lay.setContentsMargins(8, 2, 8, 2)
            lay.setSpacing(8)
            lay.addWidget(self.num)
            lay.addWidget(self.fuel, 1)
            lay.addWidget(self.liters)
            for lb in (self.order, self.problem, self.amount, self.badge):
                lb.setVisible(False)
            self.setFixedWidth(px(170))
        else:
            lay.setSpacing(px(10))
            mid = QVBoxLayout()
            mid.setSpacing(0)
            mid.addStretch(1)
            mid.addWidget(self.fuel)
            mid.addWidget(self.problem)
            mid.addStretch(1)
            data = QVBoxLayout()
            data.setSpacing(0)
            data.addStretch(1)
            data.addWidget(self.liters)
            data.addWidget(self.amount)
            data.addStretch(1)
            lay.addWidget(self.num)
            lay.addLayout(mid, 1)
            lay.addLayout(data)
            lay.addWidget(self.badge)
            self.order.setVisible(False)
        self.view: PostView | None = None
        self.selected = False
        self.marked = False
        self._style_key = None
        self.relook()

    # ---------- вид ----------

    def state(self) -> str:
        """Одно из 9 состояний спецификации (у «Магазина» — «Отключена»)."""
        return SHOP_STATE if self.view is None else trk_state(self.view.color)

    def relook(self) -> None:
        """Шрифты и размеры по текущему размеру шрифта; цвета — в restyle()."""
        self.fuel.setFont(px_font(14, bold=True))
        self.problem.setFont(px_font(12))
        self.order.setFont(px_font(12))
        self.liters.setFont(num_font(14, bold=True))
        self.amount.setFont(num_font(12))
        self.badge.setFont(px_font(12, bold=True))
        self.num.setFont(num_font(15, bold=True))
        if self.compact:
            self.num.setMinimumWidth(px(30))
        else:
            self.num.setFixedSize(px(NUM_SIZE), px(NUM_SIZE))
            self.layout().setContentsMargins(px(12), px(4), px(12), px(4))
            self.liters.setMinimumWidth(self.liters.fontMetrics().horizontalAdvance("00 000,00 л") + 4)
            self.amount.setMinimumWidth(self.liters.minimumWidth())
            self.badge.setFixedWidth(max(self.badge.fontMetrics().horizontalAdvance(t) for t in BADGES.values())
                                     + px(22))
            self.badge.setFixedHeight(self.badge.fontMetrics().height() + px(6))
        self._style_key = None
        self._elide_all()

    def set_fueling_number(self, on: bool) -> None:
        """Плашка номера по макету одна для всех состояний: налив виден заливкой строки и бейджем."""
        self.num.setProperty("fueling", bool(on))

    def _elide_problem(self) -> None:       # прежнее имя (тесты, полоса)
        self._elide_all()

    def _elide_all(self) -> None:
        self._elide(self.problem, self._problem_full)
        self._elide(self.order, self._order_full)
        self._elide(self.fuel, self._fuel_full)

    @staticmethod
    def _elide(label: QLabel, full: str) -> None:
        w = label.width()
        if w <= 1 or not full:
            label.setText(full)
            label.setToolTip("")
            return
        shown = label.fontMetrics().elidedText(full, Qt.ElideRight, w)
        label.setText(shown)
        label.setToolTip(full if shown != full else "")

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if not self.compact:
            self._fit_height()
        self._elide_all()

    def _fit_height(self) -> None:
        """Низкая строка (много ТРК на малом экране): плашка номера меньше, заметка уходит в подсказку строки."""
        h = self.height()
        side = max(px(20), min(px(NUM_SIZE), h - px(6)))
        if self.num.width() != side:
            self.num.setFixedSize(side, side)
        two_lines = self.fuel.fontMetrics().height() + self.problem.fontMetrics().height() + px(6)
        roomy = h >= two_lines
        if self.problem.isVisibleTo(self) != roomy:
            self.problem.setVisible(roomy)
            self.amount.setVisible(roomy)
        self.layout().setContentsMargins(px(12), 0 if not roomy else px(4), px(12), 0 if not roomy else px(4))
        self.setToolTip("" if roomy else self._problem_full)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self.clicked.emit(self.pump)

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802
        self.double_clicked.emit(self.pump)

    def set_view(self, v: PostView | None) -> None:
        self.view = v
        if v is None:                               # магазин
            self._fuel_full = "Магазин"
            self._order_full = ""
            self._problem_full = "—"
            self.liters.setText("—")
            self.amount.setText("—")
        else:
            self._fuel_full = v.fuel
            self._order_full = v.order
            self._problem_full = note_text(v) or "—"
            if self.compact:
                self.liters.setText(v.liters)
            else:
                liters, amount = _data_text(v)
                self.liters.setText(liters)
                self.amount.setText(amount)
        self.badge.setText(BADGES[self.state()])
        self._elide_all()
        self.restyle()

    def restyle(self) -> None:
        """Цвета строки по состоянию; выбранная — сплошная заливка, белый текст, рамка accent."""
        state = self.state()
        theme = {k: tok(k) for k in ("trk-nosignal-text", "trk-locked-text", "text")}
        bg, fg = tok(TRK_FILL[state]), trk_text(theme, state)
        muted = fg if state in ("nosignal", "locked", "disabled") else tok("text-muted")
        badge_fg, badge_br = tok("badge")[state]
        badge_bg = tok("badge-bg")
        num_bg, num_fg, num_br = tok("surface"), tok("text"), tok("border")
        if state == "nosignal":
            num_bg, num_fg, num_br = tok("num-nosignal-bg"), fg, tok("num-nosignal-br")
        elif state in ("locked", "disabled"):
            num_fg = fg
        if self.selected:                           # выбор — только рамкой: цвет строки всегда о состоянии колонки
            border = f"{px(3)}px solid {tok('accent')}"

        elif self.marked:
            border = f"{px(2)}px solid {tok('row_marked')}"
        else:
            border = f"1px solid {tok('trk-row-border') if state == 'free' else 'transparent'}"
        key = (bg, fg, muted, border, badge_fg, badge_br, badge_bg, num_bg, num_fg, num_br)
        if key == self._style_key:                  # ничего не изменилось — не трогаем стили
            return
        self._style_key = key
        r = px(8)
        self.setStyleSheet(
            f"QFrame#row{{background:{bg};border:{border};border-radius:{r}px;}}"
            f"QFrame#row QLabel{{background:transparent;color:{fg};}}"
            f"QFrame#row QLabel#num{{background:{num_bg};color:{num_fg};border:1px solid {num_br};"
            f"border-radius:{r}px;}}"
            f"QFrame#row QLabel#badge{{background:{badge_bg};color:{badge_fg};border:1px solid {badge_br};"
            f"border-radius:{px(10)}px;padding:0 {px(8)}px;}}")
        for lb in (self.problem, self.amount):
            lb.setStyleSheet(f"color:{muted};")


class PostList(QWidget):
    chosen = Signal(int)
    activated = Signal(int)                         # двойной щелчок по строке

    def __init__(self, compact: bool = False):
        super().__init__()
        self.compact = compact                      # одна горизонтальная строка постов малой высоты
        self.highlighted: int | None = None
        self.selected: int | None = None
        self.rows: dict[int, PostRow] = {}
        self._views: dict[int, PostView] = {}
        self._count = 0
        self.captions: list[QLabel] = []            # подписей столбцов в макете нет
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = QScrollArea()                 # каркас для полосы поверх второго окна; на главном — без прокрутки
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        if not compact:
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.inner = QWidget()
        self.col = QHBoxLayout(self.inner) if compact else QVBoxLayout(self.inner)
        self.col.setContentsMargins(0, 0, 0, 0)
        self.col.setSpacing(2 if compact else px(8))
        self.col.addStretch(1)                      # строки постоянной высоты — сверху, пустое место под ними
        self.scroll.setWidget(self.inner)
        outer.addWidget(self.scroll)
        if not compact:
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def relook(self) -> None:
        """Тема / размер шрифта изменились: шрифты, высоты и цвета строк пересчитать."""
        if not self.compact:
            self.col.setSpacing(self._spacing())
        for row in self.rows.values():
            row.relook()
            if self.compact:
                row.setFixedWidth(px(170))
                row.setFixedHeight(px(COMPACT_ROW_HEIGHT))
            else:
                row.setFixedHeight(self._fixed_height())
            row.restyle()
        self.updateGeometry()

    def _spacing(self) -> int:
        """Промежуток строк: 8 px (макет), при многих ТРК — 4 px, чтобы 10 постов и «Магазин» влезли в 720."""
        return px(8) if self._count <= 6 else px(4)

    def captions_visible(self) -> bool:
        return False

    def sizeHint(self) -> QSize:  # noqa: N802
        if self.compact:
            return super().sizeHint()
        n = len(self.rows)
        return QSize(super().sizeHint().width(), n * px(ROW_HEIGHT) + max(0, n - 1) * self.col.spacing())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        if self.compact:
            return super().minimumSizeHint()
        n = len(self.rows)
        return QSize(super().minimumSizeHint().width(), n * self.row_height() + max(0, n - 1) * self.col.spacing())

    def row_height(self) -> int:
        if self.compact:
            return px(COMPACT_ROW_HEIGHT)
        return row_height_for(self._count)

    def view_of(self, pump: int) -> PostView | None:
        return self._views.get(pump)

    def set_views(self, views: list[PostView]) -> None:
        pumps = [v.pump for v in views]
        if pumps != list(self.rows):
            self._rebuild(pumps)
        self._count = len(views)
        if not self.compact:
            self.col.setSpacing(self._spacing())
        self._views = {v.pump: v for v in views}
        for pump, row in self.rows.items():
            if self.compact:
                row.setFixedHeight(px(COMPACT_ROW_HEIGHT))
            else:
                row.setFixedHeight(self._fixed_height())
            row.set_view(self._views.get(pump))
        self.updateGeometry()

    def _fixed_height(self) -> int:
        room = self.height() if self.isVisible() else 10 ** 6
        return fit_row_height(len(self.rows), room, self.col.spacing())

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if not self.compact:
            h = fit_row_height(len(self.rows), self.height(), self.col.spacing())
            for row in self.rows.values():
                if row.height() != h or row.minimumHeight() != h:
                    row.setFixedHeight(h)

    def _rebuild(self, pumps: list[int]) -> None:
        for row in self.rows.values():
            row.setParent(None)
            row.deleteLater()
        self.rows = {}
        for pump in pumps:                                      # «Магазин» в списке ТРК не показывается
            row = PostRow(pump, self.compact)
            row.clicked.connect(self.chosen)
            row.double_clicked.connect(self.activated)
            row.selected = pump == self.selected
            row.marked = pump == self.highlighted
            self.col.insertWidget(self.col.count() - 1, row)    # перед растяжкой; высота строки постоянная
            self.rows[pump] = row

    def scroll_visible(self) -> bool:
        """Прокрутки на главном окне нет: строки сжимаются до минимальной высоты, а не уходят под прокрутку."""
        bar = self.scroll.horizontalScrollBar() if self.compact else self.scroll.verticalScrollBar()
        return bar.isVisible()

    def mark_selected(self, pump: int | None) -> None:
        if pump == self.selected:
            return
        self.selected = pump
        for p, row in self.rows.items():
            row.selected = p == pump
            row.restyle()

    def highlight(self, pump: int | None) -> None:
        if pump == self.highlighted:
            return
        self.highlighted = pump
        for p, row in self.rows.items():
            row.marked = p == pump
            row.restyle()


__all__ = ["PostColor", "PostList", "PostRow", "fit_row_height", "note_text", "row_height_for"]
