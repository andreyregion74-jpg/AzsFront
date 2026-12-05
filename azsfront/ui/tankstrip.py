"""Панель резервуаров под шапкой (макет): карточка на резервуар — круглый «стакан» с горизонтальным уровнем
и подписи справа: название, «к приему, л», «% заполнения», «всего, л», «вода, л», «уровень, мм».

Цвет жидкости — по заполнению: `tank-ok`, меньше половины — `tank-mid`, меньше 5 % или пусто — `tank-crit`;
нет данных (нет связи, нет замера) — пунктирный круг `tank-nodata`. Внизу стакана — слой воды.
Карточки делят ширину поровну, прокрутки нет; длинное — многоточием, полное — во всплывающей подсказке."""

from __future__ import annotations

from decimal import Decimal

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QWidget

from ..tanks import TankView, fmt_whole_liters, tank_chip_lines, tank_level_text, tank_tip
from .theme import is_large, num_font, px, px_font, qcolor, tok

STRIP_HEIGHT = 118                        # карточка: шесть строк подписей мелким шрифтом
VISIBLE = 6                               # столько карточек — с полными подписями; больше — сжимаются
SPACING = 10
PAD = 7
CIRCLE = 64                               # диаметр «стакана»
CARD_WIDTH = 200                          # ширина карточки резервуара — постоянная (не тянется по окну)
ERROR_TEXT = "Резервуары: ошибка в настройках"
CRIT_SHARE = 0.05                         # спецификация: критический — меньше 5 % или 0
MID_SHARE = 0.5                           # меньше половины — песочный
ROWS = ("к приему, л", "% заполнения", "всего, л", "вода, л", "уровень, мм")


def strip_height() -> int:
    """Высота карточки: название и пять строк подписей мелким шрифтом с полями."""
    small = QFontMetrics(px_font(12)).height()
    name = QFontMetrics(px_font(13, bold=True)).height()
    return max(px(CIRCLE) + px(14), name + 5 * small + px(12))


def pad() -> int:
    return px(PAD) if not is_large() else px(6)


def no_data(v: TankView) -> bool:
    return v.offline or v.no_measure


def fill_token(v: TankView) -> str:
    """Цвет жидкости по заполнению (спецификация, раздел 3)."""
    if v.level < CRIT_SHARE or v.remaining <= 0:
        return "tank-crit"
    return "tank-mid" if v.level < MID_SHARE else "tank-ok"


def card_alarm(v: TankView) -> bool:
    """Карточка с красной рамкой (макет v7 .tank.crit): пусто/критично, мало по настройке, тревоги (кроме мёртвого
    остатка)."""
    if no_data(v):
        return False
    return fill_token(v) == "tank-crit" or v.low or len(v.alarms) > (1 if v.dead else 0)


def _chip_colors(v: TankView) -> tuple[str, str]:
    """(фон, рамка) карточки."""
    if v.blocked:
        return tok("trk-locked"), tok("border")
    if card_alarm(v):
        return tok("tank-crit-bg"), tok("tank-crit-br")
    return tok("tank-card"), tok("border")


def _chip_style(v: TankView) -> str:
    """Карточка рисуется сама (paintEvent); стиль кнопки — только сброс рамки и фона темы."""
    bg, br = _chip_colors(v)
    return f"QPushButton{{min-height:0px;padding:0;background:{bg};border:1px solid {br};border-radius:{px(8)}px;}}"


def _pct(v: TankView) -> int:
    return int(round(max(0.0, min(1.0, float(v.level))) * 100))


def _water_share(v: TankView) -> float:
    """Доля воды по объёму (для слоя внизу стакана): вода / (остаток / доля заполнения)."""
    if v.water_l is None or v.level <= 0 or v.remaining <= 0:
        return 0.0
    capacity = v.remaining / Decimal(str(v.level))
    return max(0.0, min(1.0, float(v.water_l / capacity))) if capacity > 0 else 0.0


def card_rows(v: TankView) -> list[tuple[str, str, str]]:
    """Строки подписей: (подпись, значение, токен цвета значения)."""
    if no_data(v):
        return [("нет связи с уровнемером" if v.offline else "нет замера", "—", "text-muted")]
    water = fmt_whole_liters(v.water_l) if v.water_l is not None else "—"
    level = tank_level_text(v).removesuffix(" мм") or "—"
    return [(ROWS[0], fmt_whole_liters(v.to_receive), "text"), (ROWS[1], str(_pct(v)), "text"),
            (ROWS[2], fmt_whole_liters(v.remaining), "text"), (ROWS[3], water, "tank-water"),
            (ROWS[4], level, "tank-level")]


class _Chip(QPushButton):
    """Карточка резервуара. text() — две строки старого вида («1 · АИ-92» / «6 500 л · к приёму …») для тестов
    и доступности; на экране — стакан и подписи."""

    def __init__(self):
        super().__init__()
        self.number = 0
        self.view: TankView | None = None
        self.selected = False                    # окно «Смена»: выбранный резервуар — синяя рамка и подсветка
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)

    @property
    def bar(self) -> bool:
        """Есть ли уровень в стакане: нет при «нет связи» и «нет замера»."""
        return self.view is not None and not no_data(self.view)

    def set_view(self, v: TankView, tip: str) -> None:
        self.number = v.number
        self.view = v
        lines = tank_chip_lines(v, is_large())
        first = " · ".join(t for t in (lines[0], tank_level_text(v)) if t)
        text = f"{first}\n{lines[1]}"
        if self.text() != text:
            self.setText(text)
        if self.toolTip() != tip:
            self.setToolTip(tip)
        self.update()

    def paintEvent(self, e) -> None:  # noqa: N802
        v = self.view
        if v is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        bg, br = _chip_colors(v)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        width = 1
        if self.selected:                       # выбран: подсветка вокруг и рамка accent 2 px
            p.setPen(QPen(qcolor(tok("ptitle-bg")), px(3)))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), px(8), px(8))
            rect = rect.adjusted(px(2), px(2), -px(2), -px(2))
            br, width = tok("accent"), px(2)
        elif card_alarm(v) and not v.blocked:
            width = px(2)
        p.setPen(QPen(qcolor(br), width))
        p.setBrush(qcolor(bg))
        p.drawRoundedRect(rect, px(8), px(8))
        inner = rect.adjusted(px(10), px(8), -px(10), -px(8))
        d = min(px(CIRCLE), inner.height())
        circle = QRectF(inner.left(), inner.center().y() - d / 2, d, d)
        self._paint_glass(p, circle, v)
        text = QRectF(circle.right() + px(10), inner.top(), inner.right() - circle.right() - px(10), inner.height())
        self._paint_text(p, text, v)
        p.end()

    def _paint_glass(self, p: QPainter, c: QRectF, v: TankView) -> None:
        """Круглый «стакан»: пустая часть, жидкость горизонтальной линией снизу вверх, слой воды, процент."""
        path = QPainterPath()
        path.addEllipse(c)
        if no_data(v):
            pen = QPen(qcolor(tok("tank-nodata")), px(2), Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c.adjusted(1, 1, -1, -1))
            p.setFont(px_font(12))
            p.setPen(qcolor(tok("text-muted")))
            p.drawText(c, Qt.AlignCenter, "нет\nданных")
            return
        p.setPen(Qt.NoPen)
        p.setBrush(qcolor(tok("tank-track")))
        p.drawPath(path)
        p.save()
        p.setClipPath(path)
        share = max(0.0, min(1.0, float(v.level)))
        h = c.height() * share
        if h > 0:
            liquid = QRectF(c.left(), c.bottom() - h, c.width(), h)
            base = qcolor(tok(fill_token(v)))
            grad = QLinearGradient(liquid.topLeft(), liquid.bottomLeft())     # лёгкий градиент жидкости
            grad.setColorAt(0.0, base.lighter(108))
            grad.setColorAt(1.0, base.darker(106))
            p.fillRect(liquid, grad)
        water = c.height() * min(_water_share(v), share)
        if water > 0:
            p.fillRect(QRectF(c.left(), c.bottom() - water, c.width(), water), qcolor(tok("tank-water-fill")))
        p.restore()
        p.setPen(QPen(qcolor(tok("border")), 1))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c)
        font = num_font(15, bold=True)
        text = f"{_pct(v)}%"
        outline = QPainterPath()                    # процент читается и на жидкости, и на пустой части
        fm = QFontMetrics(font)
        w = fm.horizontalAdvance(text)
        outline.addText(QPointF(c.center().x() - w / 2, c.center().y() + fm.ascent() / 2 - fm.descent() / 2),
                        font, text)
        p.setPen(QPen(qcolor(tok("surface")), px(3), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(outline)
        p.setPen(Qt.NoPen)
        p.setBrush(qcolor(tok("text")))
        p.drawPath(outline)

    def _paint_text(self, p: QPainter, r: QRectF, v: TankView) -> None:
        """Название топлива и подписи; значения — справа, табличными цифрами."""
        name_font, small, nums = px_font(13, bold=True), px_font(12), num_font(12, bold=True)
        fm_name, fm = QFontMetrics(name_font), QFontMetrics(small)
        rows = card_rows(v)
        total = fm_name.height() + len(rows) * fm.height()
        y = r.top() + max(0.0, (r.height() - total) / 2)
        name = f"№{v.number} {v.fuel}" + (" · заблокирован" if v.blocked else "")
        p.setFont(name_font)
        p.setPen(qcolor(tok("text")))
        p.drawText(QRectF(r.left(), y, r.width(), fm_name.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   fm_name.elidedText(name, Qt.ElideRight, int(r.width())))
        y += fm_name.height()
        for label, value, color in rows:
            line = QRectF(r.left(), y, r.width(), fm.height())
            p.setFont(nums)
            vw = QFontMetrics(nums).horizontalAdvance(value)
            p.setPen(qcolor(tok(color)))
            p.drawText(line, Qt.AlignRight | Qt.AlignVCenter, value)
            p.setFont(small)
            p.setPen(qcolor(tok("text-muted")))
            p.drawText(line.adjusted(0, 0, -(vw + px(6)), 0), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(label, Qt.ElideRight, max(0, int(r.width()) - vw - px(6))))
            y += fm.height()


class TankStrip(QScrollArea):
    chosen = Signal()                    # щелчок по карточке -> «Резервуары подробно»
    menu_requested = Signal(int, QPoint) # правый щелчок: номер резервуара, глобальная точка

    def __init__(self):
        super().__init__()
        self.setObjectName("tankstrip")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)     # прокрутки нет: карточки сжимаются
        self._views: list[TankView] | None = None
        self.setFocusPolicy(Qt.NoFocus)
        self.viewport().setFocusPolicy(Qt.NoFocus)
        self.inner = QWidget()
        self.inner.setObjectName("tankstripInner")
        self.row = QHBoxLayout(self.inner)
        self.row.setSpacing(px(SPACING))
        self.setWidget(self.inner)
        self.chips: list[_Chip] = []
        self.error_label = QLabel()
        self.error_label.setVisible(False)
        self.row.addWidget(self.error_label)
        self.row.addStretch(1)                           # карточки — слева, справа пустое место
        self.relook()

    def _panel_style(self) -> str:
        return (f"QScrollArea#tankstrip{{background:{tok('tanks-panel')};border:none;"
                f"border-bottom:1px solid {tok('border')};}} QWidget#tankstripInner{{background:transparent;}}")

    def _clear(self) -> None:
        for c in self.chips:
            c.setParent(None)
            c.deleteLater()
        self.chips = []

    def chip_width(self) -> int:
        """Постоянная ширина карточки; не помещаются все — сжимаются ровно до ширины окна (прокрутки нет)."""
        n = max(1, len(self.chips))
        fit = (self.viewport().width() - 2 * px(16) - (n - 1) * px(SPACING)) // n
        return max(px(120), min(px(CARD_WIDTH), fit))

    def _fit(self) -> None:
        p = pad()
        self.row.setContentsMargins(px(16), p, px(16), p)
        self.setFixedHeight(strip_height() + 2 * p + 1)
        w = self.chip_width()
        for c in self.chips:
            if c.width() != w or c.minimumWidth() != w:
                c.setFixedWidth(w)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    def set_views(self, views: list[TankView]) -> None:
        """Обновление раз в 5 с: при том же числе резервуаров карточки меняются на месте, иначе строятся заново."""
        self._views = list(views)
        self.error_label.setVisible(False)
        self.error_label.setText("")
        if len(views) == len(self.chips):
            for b, v in zip(self.chips, views):
                b.set_view(v, tank_tip(v))
                style = _chip_style(v)
                if b.styleSheet() != style:
                    b.setStyleSheet(style)
            return
        self._clear()
        for v in views:
            b = _Chip()
            b.setFocusPolicy(Qt.NoFocus)                   # клавиши получает главное окно
            b.setStyleSheet(_chip_style(v))
            b.set_view(v, tank_tip(v))
            b.clicked.connect(self.chosen)
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda pos, c=b: self.menu_requested.emit(c.number, c.mapToGlobal(pos)))
            self.row.insertWidget(self.row.count() - 2, b)
            self.chips.append(b)
        self._fit()

    def relook(self) -> None:
        """Тема / размер шрифта изменились: карточки перерисовать."""
        self.setStyleSheet(self._panel_style())
        self.row.setSpacing(px(SPACING))
        self.error_label.setFont(px_font(14))
        for b, v in zip(self.chips, self._views or []):
            b.setStyleSheet(_chip_style(v))
            b.set_view(v, tank_tip(v))
        self._fit()

    def set_error(self, text: str = ERROR_TEXT) -> None:
        self._clear()
        self._views = None
        self.error_label.setText(text)
        self.error_label.setVisible(True)


__all__ = ["TankStrip", "card_rows", "fill_token", "strip_height"]
