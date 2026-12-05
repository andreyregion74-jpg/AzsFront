"""Общая структура отчёта: заголовок, шапка, разделы (заголовок / таблица / текст). Без Qt."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..ui.postmodel import fmt_liters, fmt_money, fmt_number

TEXT, LITERS, MONEY, NUMBER, INT, DATETIME = "text", "liters", "money", "number", "int", "datetime"
NUMERIC_KINDS = (LITERS, MONEY, NUMBER, INT)
DT_FORMAT = "%d.%m.%Y %H:%M"
GROUP, SUBTOTAL = "group", "subtotal"      # виды строки: заголовок группы на всю ширину / подытог (полужирно)


@dataclass(frozen=True)
class Col:
    title: str
    kind: str = TEXT


@dataclass
class Row:
    values: list
    alarm: bool = False
    kind: str = ""              # "" — обычная, GROUP, SUBTOTAL


@dataclass
class Table:
    cols: list[Col]
    rows: list[Row]
    total: Row | None = None


@dataclass
class Heading:
    text: str


@dataclass
class Text:
    lines: list[str]


@dataclass
class Doc:
    title: str
    head: list[str]
    sections: list[Heading | Table | Text]
    file_stem: str
    landscape: bool = False     # явно альбомная; иначе см. `is_wide`
    portrait: bool = False      # явно книжная (если не задано `landscape`), даже при широкой таблице
    compact: bool = False       # мелкий шрифт и тесные ячейки, таблицы на всю ширину


WIDE_COLS = 8


def is_wide(doc: Doc) -> bool:
    """Документу нужна альбомная страница: в нём есть таблица шире `WIDE_COLS` колонок (или задано `landscape`).
    `portrait` без `landscape` оставляет страницу книжной."""
    if doc.portrait and not doc.landscape:
        return False
    return doc.landscape or any(isinstance(s, Table) and len(s.cols) > WIDE_COLS for s in doc.sections)


def cell_text(value, kind: str) -> str:
    """Текст ячейки по виду колонки; `None` — «—», пустая строка — пусто (у любого вида)."""
    if value is None:
        return "—"
    if value == "":
        return ""
    if kind == LITERS:
        return fmt_liters(value)
    if kind == MONEY:
        return fmt_money(value)
    if kind == NUMBER:
        return fmt_number(value)
    if kind == INT:
        return str(value)
    if kind == DATETIME:
        try:
            dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        except ValueError:
            return str(value)                    # подпись («ИТОГО») в колонке дат — как есть
        return dt.strftime(DT_FORMAT)
    return str(value)


def head_lines(station: str, period_line: str, range_line: str, by: str, now: datetime) -> list[str]:
    """Шапка отчёта: АЗС, период (если есть), диапазон, кто и когда сформировал (если `by` не пуст)."""
    out = [f"АЗС: {station}"]
    if period_line:
        out.append(period_line)
    out.append(range_line)
    if by:
        out.append(f"Сформировал: {by}, {now.strftime(DT_FORMAT)}")
    return out
