"""Окно «Градуировка резервуара N»: таблица, замечания проверки, график, загрузка/выгрузка, проверка по таблице."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...levels import calfiles
from ...levels.calibration import Calibration, CalibrationError, Point, check, points_from_config, points_to_config
from .. import theme

_L = Decimal("0.001")


def _fmt(v) -> str:
    """Число для таблицы: без лишних нулей справа."""
    return format(Decimal(v).quantize(_L).normalize(), "f")


def _dec(text: str) -> Decimal | None:
    try:
        d = Decimal(text.strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _tank_limits(tank: dict) -> tuple[Decimal | None, Decimal | None]:
    """(объём, высота мм) резервуара для проверки; не заданные — None."""
    def num(key):
        try:
            d = Decimal(str(tank.get(key)))
            return d if d.is_finite() and d > 0 else None
        except (InvalidOperation, ValueError):
            return None
    return num("capacity"), num("height_mm")


class CalibrationChart(QWidget):
    """График: объём от уровня и «литров на см» (вторая ось); точки с замечаниями — красные.

    Строки — с нуля (как строки таблицы)."""

    MARGIN = (52, 12, 52, 44)          # слева, сверху, справа, снизу (снизу — деления и подпись оси в две строки)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(360, 280)
        self._points: list[Point] = []
        self._bad: set[int] = set()
        self._selected = -1
        self._mark: Decimal | None = None

    # --- данные -----------------------------------------------------------------------------------
    def set_points(self, points, remarks=()) -> None:
        self._points = [(int(h), Decimal(v)) for h, v in points]
        self._bad = {r.row - 1 for r in remarks if r.row}
        self._selected = -1
        self.update()

    def mark(self, level_mm) -> None:
        self._mark = None if level_mm is None else Decimal(level_mm)
        self.update()

    def select(self, row: int) -> None:
        self._selected = row
        self.update()

    # --- геометрия --------------------------------------------------------------------------------
    def _plot(self) -> QRectF:
        l, t, r, b = self.MARGIN
        return QRectF(l, t, max(self.width() - l - r, 10), max(self.height() - t - b, 10))

    def _ranges(self) -> tuple[float, float, float]:
        xs = max((h for h, _ in self._points), default=1) or 1
        ys = max((float(v) for _, v in self._points), default=1.0) or 1.0
        return float(xs), ys, max(self._rates(), default=1.0) or 1.0

    def _rates(self) -> list[float]:
        """Литров на см для каждого шага (вычисляется для рисования, поэтому float)."""
        out = []
        for (h0, v0), (h1, v1) in zip(self._points, self._points[1:]):
            out.append(float(v1 - v0) / ((h1 - h0) / 10) if h1 > h0 else 0.0)
        return out

    def point_at(self, row: int) -> QPointF:
        """Положение точки таблицы на линии объёма."""
        xs, ys, _ = self._ranges()
        p = self._plot()
        h, v = self._points[row]
        return QPointF(p.left() + p.width() * h / xs, p.bottom() - p.height() * float(v) / ys)

    # --- рисование --------------------------------------------------------------------------------
    def paintEvent(self, _event) -> None:
        g = QPainter(self)
        g.setRenderHint(QPainter.Antialiasing)
        g.fillRect(self.rect(), QColor(theme.tok("surface")))
        p = self._plot()
        muted, text = QColor(theme.tok("text_muted")), QColor(theme.tok("text"))
        g.setPen(QPen(QColor(theme.tok("border")), 1))
        g.drawRect(p)
        if len(self._points) < 2:
            g.setPen(muted)
            g.drawText(p, Qt.AlignCenter, "Нет данных")
            return
        xs, ys, rs = self._ranges()
        # сетка и подписи осей
        for i in range(5):
            f = i / 4
            y = p.bottom() - p.height() * f
            g.setPen(QPen(QColor(theme.tok("grid")), 1))
            g.drawLine(QPointF(p.left(), y), QPointF(p.right(), y))
            g.setPen(muted)
            g.drawText(QRectF(0, y - 8, p.left() - 4, 16), Qt.AlignRight | Qt.AlignVCenter, f"{ys * f:.0f}")
            g.drawText(QRectF(p.right() + 4, y - 8, self.MARGIN[2] - 4, 16), Qt.AlignLeft | Qt.AlignVCenter,
                       f"{rs * f:.0f}")
            x = p.left() + p.width() * f
            g.drawText(QRectF(x - 30, p.bottom() + 4, 60, 16), Qt.AlignCenter, f"{xs * f / 10:.0f}")
        g.drawText(QRectF(p.left(), p.bottom() + 22, p.width(), 18), Qt.AlignCenter,
                   "уровень, см · синяя — объём, л (слева) · зелёная — л/см (справа)")
        # линия объёма
        g.setPen(QPen(QColor(theme.tok("btn_sel_bg")), 2))
        for i in range(len(self._points) - 1):
            g.drawLine(self.point_at(i), self.point_at(i + 1))
        # линия «литров на см»: у середины шага
        g.setPen(QPen(QColor(theme.tok("ok_green")), 1.5))
        prev = None
        for i, rate in enumerate(self._rates()):
            x = p.left() + p.width() * ((self._points[i][0] + self._points[i + 1][0]) / 2) / xs
            pt = QPointF(x, p.bottom() - p.height() * rate / rs)
            if prev is not None:
                g.drawLine(prev, pt)
            prev = pt
        # проверяемый уровень
        if self._mark is not None and 0 <= float(self._mark) <= xs:
            x = p.left() + p.width() * float(self._mark) / xs
            g.setPen(QPen(text, 1, Qt.DashLine))
            g.drawLine(QPointF(x, p.top()), QPointF(x, p.bottom()))
        # точки с замечаниями и выбранная точка
        g.setPen(Qt.NoPen)
        g.setBrush(QColor(theme.tok("ind_bad")))
        for i in sorted(self._bad):
            if 0 <= i < len(self._points):
                g.drawEllipse(self.point_at(i), 4.5, 4.5)
        if 0 <= self._selected < len(self._points):
            g.setBrush(Qt.NoBrush)
            g.setPen(QPen(text, 2))
            g.drawEllipse(self.point_at(self._selected), 7, 7)


def _remark_list(parent=None) -> QListWidget:
    box = QListWidget(parent)
    box.setMaximumHeight(130)
    return box


def _fill_remarks(box: QListWidget, remarks) -> None:
    box.clear()
    for r in remarks:
        mark = "Ошибка" if r.kind == "error" else "Внимание"
        item = QListWidgetItem(f"{mark}, строка {r.row}: {r.text}")
        item.setData(Qt.UserRole, r.row)
        if r.kind == "error":
            item.setForeground(QColor(theme.tok("red_text")))
        box.addItem(item)


class PreviewDialog(QDialog):
    """Предпросмотр загруженного файла: сводка, график и замечания — до подтверждения замены."""

    def __init__(self, points, remarks, path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Градуировка из файла")
        self.points = list(points)
        lay = QVBoxLayout(self)
        top = max(self.points, key=lambda p: p[0])[0]
        vmax = max(v for _, v in self.points)
        self.info = QLabel(f"Файл: {Path(str(path)).name}\nТочек: {len(self.points)}; "
                           f"максимальный уровень: {_fmt(Decimal(top) / 10)} см; максимальный объём: {_fmt(vmax)} л")
        lay.addWidget(self.info)
        rows = [f"{_fmt(Decimal(h) / 10)}\t{_fmt(v)}" for h, v in self.points]
        shown = rows if len(rows) <= 6 else [*rows[:3], "…", *rows[-3:]]
        self.sample = QLabel("Уровень, см → объём, л\n" + "\n".join(shown))
        body = QHBoxLayout()
        body.addWidget(self.sample)
        self.chart = CalibrationChart()
        self.chart.set_points(self.points, remarks)
        body.addWidget(self.chart, 1)
        lay.addLayout(body)
        self.remarks = _remark_list()
        _fill_remarks(self.remarks, remarks)
        lay.addWidget(self.remarks)
        buttons = QDialogButtonBox()
        self.replace_button = buttons.addButton("Заменить", QDialogButtonBox.AcceptRole)
        self.cancel_button = buttons.addButton("Отмена", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)


class CalibrationDialog(QDialog):
    COLUMNS = ["Уровень, см", "Объём, л"]

    def __init__(self, tank: dict, all_tanks: list[dict], parent=None):
        super().__init__(parent)
        self.tank, self.all_tanks = tank, all_tanks
        self.setWindowTitle(f"Градуировка резервуара {tank.get('number')}")
        self.resize(980, 620)
        cal = tank.get("calibration") or {}
        self._file, self._loaded = str(cal.get("file") or ""), str(cal.get("loaded") or "")
        self._points: list[Point] = points_from_config(cal.get("points") or [])
        self._capacity, self._height = _tank_limits(tank)
        self._loading = False

        root = QVBoxLayout(self)
        main = QHBoxLayout()
        root.addLayout(main, 1)
        left = QVBoxLayout()
        main.addLayout(left, 1)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        left.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_button, self.delete_button = QPushButton("Добавить строку"), QPushButton("Удалить строку")
        row.addWidget(self.add_button)
        row.addWidget(self.delete_button)
        row.addStretch(1)
        left.addLayout(row)
        self.remarks = _remark_list()
        left.addWidget(self.remarks)

        right = QVBoxLayout()
        main.addLayout(right, 1)
        self.chart = CalibrationChart()
        right.addWidget(self.chart, 1)
        files = QHBoxLayout()
        self.load_button = QPushButton("Загрузить из файла…")
        self.export_button = QPushButton("Выгрузить…")
        self.export_all_button = QPushButton("Выгрузить все…")
        for b in (self.load_button, self.export_button, self.export_all_button):
            files.addWidget(b)
        right.addLayout(files)
        group = QGroupBox("Проверка по таблице")
        form = QFormLayout(group)
        self.check_level = QLineEdit()
        self.check_level.setPlaceholderText("уровень, см")
        self.check_volume_out = QLabel("—")
        self.check_volume = QLineEdit()
        self.check_volume.setPlaceholderText("объём, л")
        self.check_level_out = QLabel("—")
        form.addRow("Уровень, см", self.check_level)
        form.addRow("→ объём, л", self.check_volume_out)
        form.addRow("Объём, л", self.check_volume)
        form.addRow("→ уровень, см", self.check_level_out)
        right.addWidget(group)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Ok)
        self.ok_button.setText("ОК")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.table.itemChanged.connect(self._item_changed)
        self.table.currentCellChanged.connect(lambda r, *_: self.chart.select(r))
        self.add_button.clicked.connect(self._add)
        self.delete_button.clicked.connect(self._delete)
        self.remarks.itemClicked.connect(self._remark_picked)
        self.remarks.currentItemChanged.connect(lambda cur, _prev: cur and self._remark_picked(cur))
        self.load_button.clicked.connect(self._load_file)
        self.export_button.clicked.connect(self._export)
        self.export_all_button.clicked.connect(self._export_all)
        self.check_level.textChanged.connect(self._check_by_level)
        self.check_volume.textChanged.connect(self._check_by_volume)
        for b in self.findChildren(QPushButton):        # Enter в полях проверки не закрывает окно и не жмёт кнопок
            b.setAutoDefault(False)
            b.setDefault(False)
        self._refresh(fill=True)

    def keyPressEvent(self, event) -> None:  # noqa: N802 — Qt
        """Enter в полях «Проверки по таблице» не закрывает окно (кнопку ОК по умолчанию ставит сам Qt при показе)."""
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.focusWidget() in (self.check_level, self.check_volume):
            event.accept()
            return
        super().keyPressEvent(event)

    # --- таблица ----------------------------------------------------------------------------------
    def points(self) -> list[Point]:
        return list(self._points)

    def _refresh(self, fill: bool = False) -> None:
        if fill:
            current = self.table.currentRow()
            self._loading = True
            try:
                self.table.setRowCount(len(self._points))
                for r, (h, v) in enumerate(self._points):
                    self.table.setItem(r, 0, QTableWidgetItem(_fmt(Decimal(h) / 10)))
                    self.table.setItem(r, 1, QTableWidgetItem(_fmt(v)))
            finally:
                self._loading = False
            if 0 <= current < len(self._points):
                self.table.selectRow(current)
        self.remark_list = check(self._points, self._capacity, self._height)
        _fill_remarks(self.remarks, self.remark_list)
        self.chart.set_points(self._points, self.remark_list)
        self.ok_button.setEnabled(not any(r.kind == "error" for r in self.remark_list))
        self._check_by_level()
        self._check_by_volume()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        r, col = item.row(), item.column()
        value = _dec(item.text())
        if value is None or value < 0 or r >= len(self._points):
            h, v = self._points[r]
            self._loading = True
            try:
                item.setText(_fmt(Decimal(h) / 10) if col == 0 else _fmt(v))
            finally:
                self._loading = False
            return
        h, v = self._points[r]
        if col == 0:
            h = int((value * 10).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        else:
            v = value
        self._points[r] = (h, v)
        self._refresh()

    def _add(self) -> None:
        h, v = self._points[-1] if self._points else (-10, Decimal(0))
        self._points.append((h + 10, v))
        self._refresh(fill=True)
        self.table.selectRow(len(self._points) - 1)

    def _delete(self) -> None:
        r = self.table.currentRow()
        if 0 <= r < len(self._points):
            del self._points[r]
            self._refresh(fill=True)

    def select(self, row: int) -> None:
        """Выделить строку (с нуля) в таблице и точку на графике."""
        self.table.selectRow(row)
        self.chart.select(row)

    def _remark_picked(self, item: QListWidgetItem) -> None:
        row = item.data(Qt.UserRole)
        if row:
            self.select(int(row) - 1)

    # --- файлы ------------------------------------------------------------------------------------
    def _load_file(self) -> None:
        filters = ";;".join(label for label, _ in calfiles.FILE_FILTERS)
        path, chosen = QFileDialog.getOpenFileName(self, "Загрузить градуировку", "", filters)
        if not path:
            return
        kinds = dict(calfiles.FILE_FILTERS)
        kind = kinds.get(chosen) or (calfiles.KIND_XLSX if path.lower().endswith(".xlsx") else calfiles.KIND_CM)
        try:
            points = calfiles.load_points(path, kind)
        except Exception as e:  # noqa: BLE001 — файл любой: и кодировка, и доступ, и формат
            QMessageBox.warning(self, "Градуировка", f"Не удалось прочитать файл:\n{e}")
            return
        preview = PreviewDialog(points, check(points, self._capacity, self._height), path, self)
        if preview.exec() != QDialog.Accepted:
            return
        self._points = list(points)
        self._file, self._loaded = Path(path).name, datetime.now().isoformat(timespec="seconds")
        self._refresh(fill=True)

    def _save_filters(self) -> str:
        return ";;".join(["Текст, уровень в см (*.txt)", "Струна+, уровень в мм (*.txt)", "Excel (*.xlsx)"])

    def _export(self) -> None:
        path, chosen = QFileDialog.getSaveFileName(self, "Выгрузить градуировку", "", self._save_filters())
        if not path:
            return
        try:
            if path.lower().endswith(".xlsx") or "Excel" in (chosen or ""):
                calfiles.save_xlsx(path, [self._table_of(self.tank, self._points)])
            elif "Струна" in (chosen or ""):
                calfiles.save_txt_struna(path, self._points)
            else:
                calfiles.save_txt_cm(path, self.tank.get("number"), self._points)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Градуировка", f"Не удалось записать файл:\n{e}")

    def _export_all(self) -> None:
        path, _chosen = QFileDialog.getSaveFileName(self, "Выгрузить все градуировки", "", "Excel (*.xlsx)")
        if not path:
            return
        tables = []
        for t in self.all_tanks:
            if t is self.tank:
                points = self._points
            else:
                points = points_from_config((t.get("calibration") or {}).get("points") or [])
            if points:
                tables.append(self._table_of(t, points))
        try:
            calfiles.save_xlsx(path, tables)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Градуировка", f"Не удалось записать файл:\n{e}")

    def _table_of(self, tank: dict, points) -> dict:
        file = self._file if tank is self.tank else (tank.get("calibration") or {}).get("file", "")
        return {"number": tank.get("number"), "fuel": tank.get("fuel", ""), "points": list(points), "file": file}

    # --- проверка по таблице ----------------------------------------------------------------------
    def _calibration(self) -> Calibration | None:
        try:
            return Calibration(self._points)
        except (CalibrationError, ArithmeticError, ValueError):
            return None

    def _check_by_level(self, *_) -> None:
        cal, cm = self._calibration(), _dec(self.check_level.text())
        if cm is None or cal is None:
            self.check_volume_out.setText("—" if cm is None or self.check_level.text() == "" else "в таблице ошибки")
            self.chart.mark(None)
            return
        mm = cm * 10
        volume, out = cal.volume(mm)
        self.check_volume_out.setText(f"{_fmt(volume)}" + (" (вне таблицы)" if out else ""))
        self.chart.mark(mm)

    def _check_by_volume(self, *_) -> None:
        cal, vol = self._calibration(), _dec(self.check_volume.text())
        if vol is None or cal is None:
            self.check_level_out.setText("—" if vol is None or self.check_volume.text() == "" else "в таблице ошибки")
            return
        mm, out = cal.level(vol)
        self.check_level_out.setText(f"{_fmt(mm / 10)}" + (" (вне таблицы)" if out else ""))
        self.chart.mark(mm)

    # --- результат --------------------------------------------------------------------------------
    def result_calibration(self) -> dict:
        return {"points": points_to_config(self._points), "file": self._file,
                "loaded": self._loaded or datetime.now().isoformat(timespec="seconds")}
