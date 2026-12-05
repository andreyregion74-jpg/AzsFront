"""Вывод Doc в Excel (openpyxl). Без Qt. Числа — числами, а не текстом."""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .doc import DATETIME, GROUP, LITERS, MONEY, SUBTOTAL, Doc, Heading, Table, Text, cell_text

XLSX_DT_FORMAT = "dd.mm.yyyy hh:mm"
MAX_WIDTH = 50
_BAD_TITLE = re.compile(r"[\[\]:*?/\\]")


def sheet_title(title: str) -> str:
    """Имя листа: без знаков []:*?/ и обратной косой, не длиннее 31 знака (ограничение Excel)."""
    return _BAD_TITLE.sub(" ", title).strip()[:31] or "Отчёт"


def _value(v, kind: str):
    """Значение для ячейки: Decimal → float, ISO-строка в колонке DATETIME → datetime."""
    if v is None:
        return "—"
    if kind == DATETIME:
        if isinstance(v, datetime):
            return v
        try:
            return datetime.fromisoformat(str(v))
        except ValueError:
            return str(v)                    # например «Итого» в колонке дат
    if isinstance(v, Decimal):
        return float(v)
    return v


def save_xlsx(doc: Doc, path: Path) -> None:
    """Записать Doc в .xlsx; создаёт папку. Ошибки файловой системы (OSError) — наружу."""
    path = Path(path)
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title(doc.title)
    widths: dict[int, int] = {}

    def put(r: int, c: int, value, text: str, bold=False, alarm=False, fmt: str | None = None) -> None:
        cell = ws.cell(row=r, column=c, value=value)
        if bold or alarm:
            cell.font = Font(bold=bold, color="FF0000" if alarm else None)
        if fmt:
            cell.number_format = fmt
        widths[c] = max(widths.get(c, 0), len(text))

    ws.cell(row=1, column=1, value=doc.title).font = Font(bold=True)
    r = 2
    for line in doc.head:
        ws.cell(row=r, column=1, value=line)
        r += 1
    r += 1                                   # пустая строка после шапки
    for i, s in enumerate(doc.sections):
        prev = doc.sections[i - 1] if i else None
        if i and (isinstance(s, Heading) or not isinstance(prev, Heading)):
            r += 1                           # пустая строка между разделами (заголовок + его таблица — один раздел)
        if isinstance(s, Heading):
            ws.cell(row=r, column=1, value=s.text).font = Font(bold=True)
            r += 1
        elif isinstance(s, Text):
            for line in s.lines:
                ws.cell(row=r, column=1, value=line)
                r += 1
        elif isinstance(s, Table):
            r = _table(s, r, put, doc.compact)
    for c, w in widths.items():
        ws.column_dimensions[get_column_letter(c)].width = min(w + 2, MAX_WIDTH)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def _table(t: Table, r: int, put, compact: bool = False) -> int:
    for c, col in enumerate(t.cols, 1):
        put(r, c, col.title, col.title, bold=True)
    r += 1
    rows = [(row, row.kind == SUBTOTAL, row.alarm) for row in t.rows]
    if t.total is not None:
        rows.append((t.total, True, t.total.alarm))
    for row, bold, alarm in rows:
        if row.kind == GROUP:
            text = cell_text(row.values[0], "text") if row.values else ""
            put(r, 1, text, "", bold=True)      # ширину колонки группа не раздувает
            r += 1
            continue
        for c, (col, v) in enumerate(zip(t.cols, row.values), 1):
            if compact and v is None:
                continue                         # compact: нет значения — пустая ячейка, как в HTML
            fmt = XLSX_DT_FORMAT if col.kind == DATETIME else "0.00" if col.kind in (LITERS, MONEY) else None
            val = _value(v, col.kind)
            is_dt = isinstance(val, datetime)
            put(r, c, val, cell_text(val if is_dt else v, col.kind if is_dt or col.kind != DATETIME else "text"),
                bold=bold, alarm=alarm, fmt=fmt if v is not None and (is_dt or col.kind != DATETIME) else None)
        r += 1
    return r
