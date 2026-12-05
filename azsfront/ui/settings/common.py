"""Общая основа страниц окна «Параметры системы»."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QComboBox, QFormLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QTableWidget, QVBoxLayout, QWidget)

from .. import theme



def header_qss() -> str:
    """Голубая полоса: шапка «Категории» и заголовок страницы (цвета текущей темы)."""
    return f"background: {theme.tok('bar')}; color: {theme.tok('bar_text')}; padding: 6px 8px;"


def bold_font():
    f = theme.base_font()
    f.setBold(True)
    return f


def error_red() -> str:
    return theme.tok("red_text")


def grey_text() -> str:
    return theme.tok("text_muted")

PROTOCOLS = [("topaz20", "АЗТ 2.0 (Топаз)"), ("iskra", "Искра"), ("pde", "PDE (Tatsuno)"), ("livny", "Ливны (Ливенка)")]
DEFAULT_PORT = {"topaz20": dict(baudrate=4800, bytesize=7, parity="E", stopbits=2, timeout=0.4),
                "iskra": dict(baudrate=9600, bytesize=8, parity="N", stopbits=1, timeout=0.5),
                "pde": dict(baudrate=9600, bytesize=7, parity="E", stopbits=2, timeout=0.15),
                "livny": dict(baudrate=4800, bytesize=8, parity="S", stopbits=1, timeout=0.3)}
# PDE: знаков после запятой в цене
PDE_PRICE_FORMATS = [(2, "2 знака — до 99,99 ₽ (расширенный протокол — до 9999,99)"),
                     (1, "1 знак — до 999,9 ₽ (цены от 100 ₽)")]
MONEY_ROUND = [("down", "вниз (недолив, клиент не переплачивает)"), ("half", "математически"),
               ("up", "вверх (перелив)")]
# формат цены колонки по протоколу 2.0: 4 цифры на цену
PRICE_FORMATS = [(2, "2.2 — до 99,99 ₽ (заводской)"), (1, "3.1 — до 999,9 ₽ (цены от 100 ₽, параметры 440/445)"),
                 (0, "4.0 — без копеек")]
VOLUME_MODES = [("auto", "определять автоматически"), ("remaining", "остаток дозы"), ("dispensed", "отпущенная доза")]
TOPUP_MODES = [("before_confirm", "команда «U» до подтверждения налива («8»)"),
               ("confirm_first", "сразу «8», долив потом: «U» + «2»")]


FIRST_CLICK_EDIT = (QAbstractItemView.CurrentChanged | QAbstractItemView.SelectedClicked |
                    QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed |
                    QAbstractItemView.AnyKeyPressed)


def tune_table(table: QTableWidget) -> None:
    """Таблицы настроек: правка ячейки с первого щелчка (кроме таблиц только для чтения); колонки — по
    содержимому, остаток ширины — последней колонке (без растянутых пустых колонок посередине)."""
    if table.editTriggers() != QAbstractItemView.NoEditTriggers:
        table.setEditTriggers(FIRST_CLICK_EDIT)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    header.setStretchLastSection(True)
    header.setMinimumSectionSize(40)


FIELD_MAX_WIDTH = 420


def tune_form(form: QFormLayout) -> None:
    """Поля форм настроек не растягиваются на всю ширину окна: строка, список, счётчик — не шире
    FIELD_MAX_WIDTH (список — не уже своего самого длинного пункта)."""
    for row in range(form.rowCount()):
        item = form.itemAt(row, QFormLayout.FieldRole)
        w = item.widget() if item is not None else None
        if isinstance(w, (QLineEdit, QComboBox, QAbstractSpinBox)) and w.maximumWidth() >= 16777215:
            w.setMaximumWidth(max(FIELD_MAX_WIDTH, w.sizeHint().width()))


def com_ports() -> list[str]:
    try:
        from serial.tools import list_ports
        return [p.device for p in list_ports.comports()]
    except Exception:  # noqa: BLE001
        return []


def com_numbers() -> list[int]:
    """Номера COM-портов, которые есть в системе (COM3 → 3), по возрастанию."""
    out = set()
    for name in com_ports():
        digits = name.upper().removeprefix("COM")
        if digits.isdigit():
            out.add(int(digits))
    return sorted(out)


class ComPortBox(QComboBox):
    """Номер COM-порта кассы: список портов системы (обновляется при каждом раскрытии) и ручной ввод «COM7» / «7».
    Интерфейс как у QSpinBox: `value()`, `setValue(n)`, сигнал `valueChanged(int)`."""

    valueChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None, ports=com_numbers):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self._ports = ports
        self._value = 1
        self._refresh(1)
        self.currentTextChanged.connect(self._text_changed)

    def _refresh(self, keep: int) -> None:
        have = self._ports()
        self.blockSignals(True)
        try:
            self.clear()
            for n in sorted({*have, keep}):
                self.addItem(f"COM{n}" if n in have else f"COM{n} (нет в системе)", n)
            self.setCurrentIndex(self.findData(keep))
            self.setEditText(f"COM{keep}")
        finally:
            self.blockSignals(False)

    @staticmethod
    def parse(text: str) -> int | None:
        digits = text.strip().upper().removeprefix("COM").split(" ")[0]
        return int(digits) if digits.isdigit() and 1 <= int(digits) <= 255 else None

    def value(self) -> int:
        return self._value

    def setValue(self, n: int) -> None:  # noqa: N802 — как у QSpinBox
        n = int(n)
        changed = n != self._value
        self._value = n
        self._refresh(n)
        if changed:
            self.valueChanged.emit(n)

    def _text_changed(self, text: str) -> None:
        n = self.parse(text)
        if n is not None and n != self._value:
            self._value = n
            self.valueChanged.emit(n)

    def showPopup(self) -> None:  # noqa: N802
        self._refresh(self._value)              # порт могли вставить или вынуть — список свежий
        super().showPopup()


def make_combo(items: list[tuple], parent: QWidget | None = None) -> QComboBox:
    box = QComboBox(parent)
    for value, text in items:
        box.addItem(text, value)
    return box


def set_combo(box: QComboBox, data) -> None:
    index = box.findData(data)
    box.setCurrentIndex(index if index >= 0 else 0)


def combo(items: list[tuple], current) -> QComboBox:
    box = make_combo(items)
    set_combo(box, current)
    return box


def grey_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {grey_text()};")
    return label


def header_label(text: str, parent: QWidget | None = None) -> QLabel:
    label = QLabel(text.upper(), parent)
    label.setAlignment(Qt.AlignCenter)
    label.setStyleSheet(header_qss())
    f = theme.base_font()
    f.setBold(True)
    label.setFont(f)
    return label


class Page(QWidget):
    """Страница справа. Подкласс кладёт свои виджеты в `self.body` (QVBoxLayout).

    Необязательные методы для дочерних узлов дерева (окно вызывает их, если они есть):
      tree_children() -> list[tuple[str, str]]   — (id узла, текст) под этой страницей;
      select_child(child_id: str) -> None   — выбрать запись, когда открыт дочерний узел.
    Если у страницы нет `tree_children()`, окно строит узлы само по рабочей копии (линии, ТРК, основания).
    """

    changed = Signal()

    def __init__(self, page_id: str, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.page_id = page_id
        self.title = title
        self.fields: dict[str, QWidget] = {}        # имя поля -> виджет, для подсветки в show_error
        self._flagged: dict[QWidget, str] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.title_bar = header_label(title)
        outer.addWidget(self.title_bar)
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {error_red()}; padding: 4px 8px;")
        self.error_label.setFont(bold_font())
        self.error_label.hide()
        outer.addWidget(self.error_label)
        content = QWidget()
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(12, 8, 12, 8)
        outer.addWidget(content, 1)

    def load(self, cfg: dict) -> None:
        """Перечитать значения из рабочей копии (подкласс переопределяет)."""

    def ask_delete(self, text: str) -> bool:
        """Вопрос перед удалением ТРК / линии / уровнемера (в тестах подменяется)."""
        return QMessageBox.question(self, "Удаление", f"Удалить {text}? До «Сохранить» изменения можно "
                                    f"отменить, закрыв окно без сохранения.") == QMessageBox.Yes

    def show_error(self, text: str, field: str = "") -> None:
        self.clear_error()
        self.error_label.setText(text)
        self.error_label.show()
        widget = self.fields.get(field) if field else None
        if widget is not None:
            self._flagged[widget] = widget.styleSheet()
            widget.setStyleSheet(f"{widget.styleSheet()} border: 2px solid {error_red()};")

    def clear_error(self) -> None:
        self.error_label.hide()
        self.error_label.clear()
        for widget, old in self._flagged.items():
            widget.setStyleSheet(old)
        self._flagged.clear()


class GreyPage(Page):
    def __init__(self, title: str, module: str, page_id: str = "", parent: QWidget | None = None):
        super().__init__(page_id, title, parent)
        self.module = module
        label = QLabel(f"Будет с модулем {module}")
        label.setAlignment(Qt.AlignCenter)
        label.setFont(theme.px_font(16))
        label.setStyleSheet(f"color: {theme.tok('text_muted')};")
        self.body.addStretch(1)
        self.body.addWidget(label)
        self.body.addStretch(2)
