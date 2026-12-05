"""Страница окна «Параметры системы»: «Скидки» (обзор) и карточка скидки (узел «discount:<код>»)."""

from __future__ import annotations

from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ...discounts.model import ALL_FUELS, KIND_TITLES, KINDS
from .common import Page
from .pages_general import _Guarded

ALL_TITLE = "Все"


def discount_code(child_id: str) -> int | None:
    """Код скидки из id узла «discount:<код>»; None — не целое."""
    try:
        return int(child_id.split(":", 1)[1])
    except (IndexError, ValueError):
        return None


class DiscountCard(Page):
    """Карточка одной скидки; живёт внутри `DiscountsPage`."""

    COLUMNS = ["Топливо", "От, л", "Вид", "Величина"]

    def __init__(self, page_id: str = "discount:", parent=None):
        super().__init__(page_id, "Скидка", parent)
        self.title_bar.hide()
        self.cfg: dict = {}
        self.code: int | None = None
        self._loading = False
        form = QFormLayout()
        self.code_edit = QLineEdit()
        self.code_edit.setReadOnly(True)
        form.addRow("Код", self.code_edit)
        self.name = QLineEdit()
        form.addRow("Название", self.name)
        self.enabled = QCheckBox("Включена")
        form.addRow(self.enabled)
        self.body.addLayout(form)
        self.body.addWidget(QLabel("Ступени"))
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.body.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_step_button = QPushButton("Добавить ступень")
        self.delete_step_button = QPushButton("Удалить ступень")
        row.addWidget(self.add_step_button)
        row.addWidget(self.delete_step_button)
        row.addStretch(1)
        self.body.addLayout(row)
        self.fields.update({"code": self.code_edit, "name": self.name, "enabled": self.enabled,
                            "steps": self.table})
        self.name.textChanged.connect(lambda t: self._set("name", t))
        self.enabled.toggled.connect(lambda v: self._set("enabled", bool(v)))
        self.table.itemChanged.connect(self._item_changed)
        self.add_step_button.clicked.connect(self._add_step)
        self.delete_step_button.clicked.connect(self._delete_step)

    @property
    def discount(self) -> dict | None:
        return next((d for d in self.cfg.get("discounts") or [] if isinstance(d, dict) and d.get("code") == self.code
                     and not isinstance(d.get("code"), bool)), None)

    def show_discount(self, code: int) -> None:
        self.code = code
        self.page_id = f"discount:{code}"
        d = self.discount or {}
        self._loading = True
        try:
            self.code_edit.setText(str(code))
            self.name.setText(str(d.get("name", "")))
            self.enabled.setChecked(bool(d.get("enabled", True)))
            self._fill_steps()
        finally:
            self._loading = False

    def _steps(self) -> list:
        d = self.discount
        if d is None:
            return []
        if not isinstance(d.get("steps"), list):
            d["steps"] = []
        return d["steps"]

    def _fill_steps(self) -> None:
        was = self._loading
        self._loading = True
        try:
            self.table.setRowCount(0)
            fuels = [str(f.get("name", "")) for f in self.cfg.get("fuels") or []]
            for s in self._steps():
                s = s if isinstance(s, dict) else {}
                r = self.table.rowCount()
                self.table.insertRow(r)
                fuel = QComboBox()
                fuel.addItem(ALL_TITLE, ALL_FUELS)
                for name in fuels:
                    fuel.addItem(name, name)
                current = str(s.get("fuel", ALL_FUELS))
                if fuel.findData(current) < 0:            # топливо переименовано/удалено — показать как есть
                    fuel.addItem(current, current)
                fuel.setCurrentIndex(fuel.findData(current))
                fuel.currentIndexChanged.connect(lambda _i, b=fuel: self._combo_changed(b, 0, "fuel"))
                self.table.setCellWidget(r, 0, fuel)
                self.table.setItem(r, 1, QTableWidgetItem(str(s.get("from", ""))))
                kind = QComboBox()
                for k in KINDS:
                    kind.addItem(KIND_TITLES[k], k)
                current = s.get("kind")
                if kind.findData(current) < 0:
                    kind.addItem(str(current), current)
                kind.setCurrentIndex(kind.findData(current))
                kind.currentIndexChanged.connect(lambda _i, b=kind: self._combo_changed(b, 2, "kind"))
                self.table.setCellWidget(r, 2, kind)
                self.table.setItem(r, 3, QTableWidgetItem(str(s.get("value", ""))))
        finally:
            self._loading = was

    def _edited(self) -> None:
        self.clear_error()
        self.changed.emit()

    def _set(self, field: str, value) -> None:
        d = self.discount
        if self._loading or d is None:
            return
        d[field] = value
        self._edited()

    def _row_of(self, widget: QWidget, col: int) -> int:
        return next((r for r in range(self.table.rowCount()) if self.table.cellWidget(r, col) is widget), -1)

    def _combo_changed(self, box: QComboBox, col: int, key: str) -> None:
        r = self._row_of(box, col)
        steps = self._steps()
        if self._loading or r < 0 or r >= len(steps) or not isinstance(steps[r], dict):
            return
        steps[r][key] = box.currentData()
        self._edited()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        steps = self._steps()
        r = item.row()
        key = {1: "from", 3: "value"}.get(item.column())
        if self._loading or key is None or r >= len(steps) or not isinstance(steps[r], dict):
            return
        steps[r][key] = item.text().strip()           # число строкой, как введено (запятая допустима)
        self._edited()

    def _add_step(self) -> None:
        if self.discount is None:
            return
        self._steps().append({"fuel": ALL_FUELS, "from": "0", "kind": "rub", "value": ""})
        self._fill_steps()
        self.table.selectRow(self.table.rowCount() - 1)
        self._edited()

    def _delete_step(self) -> None:
        r = self.table.currentRow()
        steps = self._steps()
        if r < 0 or r >= len(steps):
            return
        del steps[r]
        self._fill_steps()
        self._edited()


class DiscountsPage(_Guarded):
    COLUMNS = ["Код", "Название", "Включена", "Ступеней"]

    def __init__(self, page_id: str = "discounts", parent=None):
        super().__init__(page_id, "Скидки", parent)
        self.stack = QStackedWidget()
        self.body.addWidget(self.stack, 1)
        overview = QWidget()
        lay = QVBoxLayout(overview)
        lay.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.cellDoubleClicked.connect(self._open_row)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_button = QPushButton("Добавить")
        self.delete_button = QPushButton("Удалить")
        row.addWidget(self.add_button)
        row.addWidget(self.delete_button)
        row.addWidget(QLabel("Двойной щелчок или узел в дереве — карточка скидки"))
        row.addStretch(1)
        lay.addLayout(row)
        self.stack.addWidget(overview)
        self.card = DiscountCard()
        self.card.changed.connect(self._card_changed)
        self.stack.addWidget(self.card)
        self.fields.update(self.card.fields)       # ошибка проверки подсвечивает поле карточки
        self.add_button.clicked.connect(self._add)
        self.delete_button.clicked.connect(self._delete)

    def _discounts(self) -> list:
        raw = self.cfg.get("discounts")
        return raw if isinstance(raw, list) else []

    @staticmethod
    def _code(d) -> int | None:
        code = d.get("code") if isinstance(d, dict) else None
        return code if isinstance(code, int) and not isinstance(code, bool) else None

    def _codes(self) -> list[int]:
        return [c for c in (self._code(d) for d in self._discounts()) if c is not None]

    def tree_children(self) -> list[tuple[str, str]]:
        return [(f"discount:{c}", str(d.get("name") or f"Скидка {c}"))
                for d in self._discounts() if (c := self._code(d)) is not None]

    def show_overview(self) -> None:
        self.stack.setCurrentIndex(0)
        self._fill()

    def select_child(self, child_id: str) -> None:
        code = discount_code(child_id)
        if code is not None and code in self._codes():
            self.card.show_discount(code)
            self.stack.setCurrentWidget(self.card)
            self.clear_error()

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self.card.cfg = cfg
        if self.stack.currentWidget() is self.card and self.card.code in self._codes():
            self.card.show_discount(self.card.code)
        else:
            self.stack.setCurrentIndex(0)
        self._fill()

    def _fill(self) -> None:
        self.table.setRowCount(0)
        for d in self._discounts():
            d = d if isinstance(d, dict) else {}
            steps = d.get("steps")
            r = self.table.rowCount()
            self.table.insertRow(r)
            texts = [str(d.get("code", "")), str(d.get("name", "")), "да" if d.get("enabled", True) else "нет",
                     str(len(steps) if isinstance(steps, list) else 0)]
            for col, text in enumerate(texts):
                self.table.setItem(r, col, QTableWidgetItem(text))

    def _card_changed(self) -> None:
        self._fill()
        self.changed.emit()

    def _open_row(self, r: int, _c: int) -> None:
        item = self.table.item(r, 0)
        window = self.window()
        if item is not None and hasattr(window, "open_page"):
            window.open_page(f"discount:{item.text()}")

    def confirm(self, text: str) -> bool:
        """Вопрос перед удалением скидки (в тестах подменяется)."""
        return QMessageBox.question(self, "Удаление", text) == QMessageBox.Yes

    def _add(self) -> None:
        code = max(self._codes(), default=0) + 1
        self.cfg.setdefault("discounts", [])
        if not isinstance(self.cfg["discounts"], list):
            self.cfg["discounts"] = []
        self.cfg["discounts"].append({"code": code, "name": f"Скидка {code}", "enabled": True, "steps": []})
        self._fill()
        self.table.selectRow(self.table.rowCount() - 1)
        self.clear_error()
        self.changed.emit()

    def _delete(self) -> None:
        r = self.table.currentRow()
        items = self._discounts()
        if r < 0 or r >= len(items):
            return
        d = items[r]
        code = self._code(d)
        name = str(d.get("name", "")) if isinstance(d, dict) else ""
        attached = [n for n, p in (self.cfg.get("payments") or {}).items()
                    if code is not None and isinstance((p or {}).get("discounts"), list) and code in p["discounts"]]
        if attached:
            text = f"Скидка «{name}» прикреплена к: {', '.join(attached)}. Открепить и удалить?"
        else:
            text = f"Удалить скидку «{name}»? До «Сохранить» изменения можно отменить, закрыв окно без сохранения."
        if not self.confirm(text):
            return
        del items[r]
        for n in attached:
            basis = self.cfg["payments"][n]
            basis["discounts"] = [c for c in basis["discounts"] if c != code]
            if not basis["discounts"]:
                del basis["discounts"]
        self.stack.setCurrentIndex(0)
        self._fill()
        self.clear_error()
        self.changed.emit()


def create_pages() -> list[Page]:
    return [DiscountsPage()]
