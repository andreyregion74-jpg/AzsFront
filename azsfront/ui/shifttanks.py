"""Блок «Резервуарный парк» окна «Смена» (как в «Управлении»): карточки резервуаров постоянной ширины в ряд —
стакан с уровнем и подписи «к приему / % заполнения / всего / вода / уровень»; щелчок по карточке выбирает резервуар
(синяя рамка) и показывает под карточками таблицу движения за смену: «Уровень, мм», «Объём, л», «Плотность, кг/м³» ×
«На начало смены … Вода». Отрицательная разница — красным жирным. Расчёт — `levels/shift_tanks.py`; блок только
показывает. Ручной замер — кнопкой «Ручной замер топлива» внизу окна (здесь — скрытая `btn_measure`)."""

from __future__ import annotations

from decimal import Decimal
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..levels.shift_tanks import COLUMNS, TankShift
from ..tanks import TankView
from . import theme
from .postmodel import fmt_number
from .tankstrip import CARD_WIDTH, _Chip, _chip_style, strip_height
from ..tanks import tank_tip

TITLE = "Резервуарный парк"
MEASURE = "Ручной замер топлива"
MEASURE_TIP = "Ручной замер — только в открытой смене"
DASH = "—"
# строки таблицы движения (без массы и температуры) и подписи колонок окна «Смена»
ROW_H = 30                  # высота строки таблицы движения (не растягивается на весь блок)
ROWS: list[tuple[str, str]] = [("level_mm", "Уровень, мм"), ("volume_l", "Объём, л"), ("density", "Плотность, кг/м³")]
CAPTIONS = {"start": "На начало смены", "received": "Приход ГСМ", "sold": "Пролив через ТРК",
            "calc": "На конец расчёт", "fact": "На конец факт", "diff": "Разница", "water": "Вода"}


def section_caption(text: str) -> QLabel:
    """Заголовок раздела окна «Смена» — полужирный, одинаковый у всех блоков."""
    lb = QLabel(text)
    lb.setFont(theme.px_font(15, bold=True))
    return lb


def tank_button_text(t: TankShift, capacity: Decimal | None) -> str:
    """Подпись резервуара (для доступности и прежних тестов): «1 · АИ-92» и остаток на конец с долей ёмкости."""
    head = f"{t.number} · {t.fuel}"
    end = t.cols.get("fact")
    v = end.volume_l if end is not None else None
    if v is None:
        calc = t.cols.get("calc")
        v = calc.volume_l if calc is not None else None
    if v is None:
        return f"{head}\n{DASH}"
    tail = f"{fmt_number(v)} л"
    if capacity:
        tail += f" · {round(v * 100 / capacity)}%"
    return f"{head}\n{tail}"


class ShiftTanksBlock(QFrame):
    """compute() — резервуары за смену (таблица движения); views() — карточки (как в «Управлении»)."""

    def __init__(self, compute: Callable[[], list[TankShift]], measure: Callable[[int], None],
                 capacity: Callable[[int], Decimal | None] = lambda n: None,
                 views: Callable[[], list[TankView]] = lambda: []):
        super().__init__()
        self.setObjectName("shiftCard")
        self.compute, self.measure, self.capacity, self.views = compute, measure, capacity, views
        self._tanks: list[TankShift] = []
        self._views: dict[int, TankView] = {}
        self._selected: int | None = None
        self._measure_on = True
        self.title = section_caption(TITLE)
        self.caption = QLabel()
        self.caption.setFont(theme.px_font(15, bold=True))
        self.btn_measure = QPushButton(MEASURE)        # кнопка — внизу окна «Смена»; эта — для тестов и клавиш
        self.btn_measure.hide()
        self.tank_buttons: list[_Chip] = []
        self.cards = QWidget()
        self.tank_row = QHBoxLayout(self.cards)
        self.tank_row.setContentsMargins(theme.px(12), theme.px(6), theme.px(12), theme.px(2))
        self.tank_row.setSpacing(theme.px(10))
        self.tank_row.addStretch(1)
        self.table = QTableWidget(len(ROWS), len(COLUMNS))
        self.table.setHorizontalHeaderLabels([CAPTIONS.get(key, cap) for key, cap in COLUMNS])
        self.table.setVerticalHeaderLabels([cap for _, cap in ROWS])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)   # колонки на всю ширину
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)       # строки обычной высоты, не растягиваются
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setFont(theme.num_font(14))
        self.table.horizontalHeader().setFont(theme.px_font(13, bold=True))
        self.table.verticalHeader().setFont(theme.px_font(14))
        self.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        for c in range(len(COLUMNS)):
            self.table.horizontalHeaderItem(c).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()

        head = QFrame()
        head.setObjectName("shiftCardHead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(theme.px(12), theme.px(4), theme.px(12), theme.px(4))
        hl.addWidget(self.title)
        hl.addWidget(self.caption)
        hl.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, theme.px(6))
        lay.setSpacing(theme.px(2))
        lay.addWidget(head)
        lay.addWidget(self.cards)
        body = QVBoxLayout()
        body.setContentsMargins(theme.px(12), 0, theme.px(12), 0)
        body.addWidget(self.table)
        body.addWidget(self.error)
        body.addStretch(1)                                  # свободное место — под таблицей
        lay.addLayout(body, 1)
        self.cards.setFixedHeight(strip_height() + theme.px(8))
        self.table.verticalHeader().setMinimumSectionSize(theme.px(24))
        self.table.verticalHeader().setDefaultSectionSize(theme.px(ROW_H))
        self.table.horizontalHeader().setFixedHeight(theme.px(26))
        self.table.setFixedHeight(theme.px(26) + len(ROWS) * theme.px(ROW_H) + 2 * self.table.frameWidth() + 2)
        self.btn_measure.clicked.connect(self._on_measure)

    # ---------- выбор ----------

    def selected(self) -> int | None:
        return self._selected if any(t.number == self._selected for t in self._tanks) else None

    def select(self, number: int) -> None:
        """Выбрать резервуар по номеру — как щелчок по его карточке."""
        if any(t.number == number for t in self._tanks):
            self._selected = number
            self._show_selected()

    def set_measure_enabled(self, on: bool) -> None:
        """Ручной замер — только в открытой смене (с подсказкой)."""
        self._measure_on = on
        self._sync_button()

    def measure_allowed(self) -> bool:
        return self._measure_on and self.selected() is not None and not self.error.isVisibleTo(self)

    def _sync_button(self) -> None:
        self.btn_measure.setEnabled(self.measure_allowed())
        self.btn_measure.setToolTip("" if self._measure_on else MEASURE_TIP)

    # ---------- карточки ----------

    def _set_cards(self, tanks: list[TankShift]) -> None:
        for b in self.tank_buttons:
            self.tank_row.removeWidget(b)
            b.deleteLater()
        self.tank_buttons = []
        for i, t in enumerate(tanks):
            b = _Chip()
            b.setFocusPolicy(Qt.NoFocus)
            b.setFixedWidth(theme.px(CARD_WIDTH))
            b.clicked.connect(lambda _=False, n=t.number: self.select(n))
            self.tank_row.insertWidget(i, b)
            self.tank_buttons.append(b)
        self._paint_cards()

    def _paint_cards(self) -> None:
        for b, t in zip(self.tank_buttons, self._tanks):
            v = self._views.get(t.number) or TankView(t.number, t.fuel, Decimal(0), Decimal(0), 0.0, False,
                                                      offline=True)
            b.selected = t.number == self._selected
            b.setStyleSheet(_chip_style(v))
            b.set_view(v, tank_tip(v))
            b.setText(tank_button_text(t, self.capacity(t.number)))
            b.update()

    def update_view(self) -> None:
        """Пересчитать по журналам; выбранный резервуар сохраняется по номеру, иначе — первый."""
        keep = self._selected
        try:
            tanks = self.compute()
            self._views = {v.number: v for v in self.views()}
        except Exception as e:  # noqa: BLE001 — испорченная запись: вместо таблицы причина, окно живёт
            self._tanks = []
            self._set_cards([])
            self.caption.clear()
            self.table.hide()
            self.error.setText(f"Резервуары: {str(e) or type(e).__name__}")
            self.error.show()
            self._sync_button()
            return
        self.error.hide()
        self.table.show()
        self._tanks = tanks
        numbers = [t.number for t in tanks]
        self._selected = keep if keep in numbers else (numbers[0] if numbers else None)
        if [b.number for b in self.tank_buttons] != numbers or len(self.tank_buttons) != len(tanks):
            self._set_cards(tanks)
        self._show_selected()

    def _show_selected(self) -> None:
        self._paint_cards()
        t = next((t for t in self._tanks if t.number == self._selected), None)
        if t is None:
            self.caption.clear()
            for r in range(len(ROWS)):
                for c in range(len(COLUMNS)):
                    self.table.setItem(r, c, None)
            self._sync_button()
            return
        self.caption.setText(f": № {t.number} {t.fuel}")
        red = QColor(theme.tok("red_text"))
        for r, (attr, _) in enumerate(ROWS):
            for c, (key, _) in enumerate(COLUMNS):
                v = getattr(t.cols[key], attr)
                it = QTableWidgetItem(DASH if v is None else fmt_number(v))
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if key == "diff" and v is not None and v < 0:      # недостача — красным жирным
                    it.setForeground(red)
                    f = theme.num_font(15, bold=True)
                    it.setFont(f)
                self.table.setItem(r, c, it)
        self._sync_button()

    def _on_measure(self) -> None:
        n = self.selected()
        if n is not None and self.measure_allowed():
            self.measure(n)
