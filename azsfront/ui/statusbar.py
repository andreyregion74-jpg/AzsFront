"""Статусбар (макет): «Устройства» — цветные точки с подписью состояния, сообщение оператора, часы.

Прижат к нижнему краю окна, высота ~30 px. Точка: онлайн — `dot-ok`, внимание — `dot-warn`, ошибка — `dot-err`,
не подключено — `dot-off`. Показываются только устройства, состояние которых программа знает (касса)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy

from ..messages import Level, Message
from .theme import num_font, px, px_font, tok


class _ClickLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self.clicked.emit()


STATES = ("ok", "warn", "bad", "off")        # онлайн / внимание / нет связи / не подключено
STATE_WORDS = {"ok": "онлайн", "warn": "внимание", "bad": "нет связи", "off": "не подключена"}
DOT_TOKENS = {"ok": "dot-ok", "warn": "dot-warn", "bad": "dot-err", "off": "dot-off"}
DEFAULT_INDICATORS = (("kkt", "Касса"),)    # ОФД, ТС ПИоТ, модуль — когда программа будет знать их состояние
HEIGHT = 30


class StatusLine(QFrame):
    history_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("statusbar")
        self._msg, self._n, self._total = None, 0, 0
        self._full = ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(px(16), 0, px(16), 0)
        lay.setSpacing(px(16))
        self.chips: list[QLabel] = []
        lb = QLabel("Устройства")
        lb.setObjectName("devHead")
        self.chips.append(lb)
        lay.addWidget(lb)
        self.indicators: dict[str, tuple[QLabel, QLabel, list]] = {}   # ключ -> (точка, подпись, [состояние, имя])
        for key, text in DEFAULT_INDICATORS:
            self._add_indicator(lay, key, text, lay.count())
        self.text = _ClickLabel()
        self.text.setAlignment(Qt.AlignCenter)
        self.text.setCursor(Qt.PointingHandCursor)
        self.text.setMinimumWidth(1)                   # длинное сообщение не растягивает окно: сокращается «…»
        self.text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.text.clicked.connect(self.history_requested)
        lay.addWidget(self.text, 1)
        self.clock = QLabel()
        self.clock.setObjectName("clock")
        lay.addWidget(self.clock)
        self.relook()
        self.show_message(None, 0, 0)

    def _add_indicator(self, lay, key: str, text: str, at: int) -> None:
        dot, cap = QLabel("●"), QLabel()
        cap.setObjectName("devCap")
        self.indicators[key] = (dot, cap, ["off", text])
        lay.insertWidget(at, dot)
        lay.insertWidget(at + 1, cap)
        lay.setSpacing(px(16))
        self._caption(key)

    def _caption(self, key: str) -> None:
        dot, cap, st = self.indicators[key]
        cap.setText(f"{st[1]}: {STATE_WORDS[st[0]]}")

    def set_indicator(self, key: str, text: str, state: str) -> None:
        """Индикатор устройства: state — "ok", "warn", "bad", "off"; text — название («Касса», «Касса (ЭМУЛЯТОР)»)."""
        if state not in STATES:
            raise ValueError(f"состояние индикатора: {state!r}")
        if key not in self.indicators:
            self._add_indicator(self.layout(), key, text, self.layout().count() - 2)
            self.relook()
        dot, cap, st = self.indicators[key]
        st[0], st[1] = state, text
        self._caption(key)
        self._paint(dot, state)

    def indicator_text(self, key: str) -> str:
        return self.indicators[key][2][1]

    def indicator_state(self, key: str) -> str:
        return self.indicators[key][2][0]

    def indicator_dot(self, key: str) -> QLabel:
        return self.indicators[key][0]

    @staticmethod
    def _paint(dot: QLabel, state: str) -> None:
        dot.setStyleSheet(f"color:{tok(DOT_TOKENS[state])};background:transparent;")

    def relook(self) -> None:
        self.setFixedHeight(px(HEIGHT))
        small = px_font(12)
        for dot, cap, st in self.indicators.values():
            self._paint(dot, st[0])
            dot.setFont(px_font(11))
            cap.setFont(small)
            cap.setContentsMargins(0, 0, 0, 0)
        for lb in self.chips:
            lb.setFont(px_font(12, bold=True))
            lb.setStyleSheet(f"color:{tok('text')};")
        self.text.setFont(small)
        self.clock.setFont(num_font(12, bold=True))
        self.show_message(self._msg, self._n, self._total)

    def show_message(self, msg: Message | None, n: int, total: int) -> None:
        self._msg, self._n, self._total = msg, n, total
        if msg is None:
            self._full = ""
            self.text.setText("")
            self.text.setToolTip("")
            self.text.setStyleSheet("background:transparent;")
            return
        bg, fg = tok({Level.RED: "red_msg", Level.GREY: "grey_msg", Level.GREEN: "green_msg"}.get(msg.level, "yellow_msg"))
        suffix = f" ({n} из {total})" if total > 1 else ""
        self._full = msg.text + suffix
        self.text.setStyleSheet(f"background:{bg};color:{fg};padding:{px(2)}px {px(10)}px;border-radius:{px(6)}px;")
        self._fit()

    def _fit(self) -> None:
        """Одна строка; не влезло — с многоточием справа, полный текст во всплывающей подсказке."""
        full = self._full
        if not full:
            return
        w = max(self.text.width() - px(24), 20)
        shown = self.text.fontMetrics().elidedText(full, Qt.ElideRight, w)
        self.text.setText(shown)
        self.text.setToolTip(full if shown != full else "")

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    def set_clock(self, text: str) -> None:
        self.clock.setText(text)
