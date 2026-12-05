"""Файлы градуировки: чтение и выгрузка .txt (см), .txt Струны+ (мм), .xlsx. Без Qt."""
from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import openpyxl

from .calibration import CalibrationError, Point

KIND_CM = "cm"
KIND_STRUNA = "struna_mm"
KIND_XLSX = "xlsx"

FILE_FILTERS: list[tuple[str, str]] = [
    ("Текст, уровень в см (*.txt *.csv)", KIND_CM),
    ("Струна+, уровень в мм (*.txt)", KIND_STRUNA),
    ("Excel (*.xlsx)", KIND_XLSX),
]

_NUM = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
_ONE = Decimal(1)
_L = Decimal("0.001")


def _dec(s) -> Decimal:
    return Decimal(str(s).replace(",", "."))


def _to_mm(level: Decimal, kind: str) -> int:
    """Уровень из файла → целые мм."""
    if kind != KIND_STRUNA:
        level = level * 10
    return int(level.quantize(_ONE, ROUND_HALF_UP))


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def _txt_pairs(path: Path, kind: str) -> list[Point]:
    pts: list[Point] = []
    for n, line in enumerate(_read_text(path).splitlines(), 1):
        nums = _NUM.findall(line)
        if not nums:
            continue
        if not pts and any(c.isalpha() for c in line):
            continue        # шапка до первой пары («Резервуар 1», «Резервуар 1 АИ-92») — сколько бы в ней ни было чисел
        if len(nums) != 2:
            raise CalibrationError(f"строка {n}: ожидается два числа (уровень и объём), найдено {len(nums)}")
        try:
            pts.append((_to_mm(_dec(nums[0]), kind), _dec(nums[1])))
        except (InvalidOperation, ValueError):
            raise CalibrationError(f"строка {n}: не удалось разобрать числа") from None
    return pts


def _xlsx_pairs(path: Path) -> list[Point]:
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as e:
        raise CalibrationError(f"не удалось открыть Excel-файл: {e}") from None
    try:
        ws = wb.worksheets[0]
        pts: list[Point] = []
        for row in ws.iter_rows(values_only=True):
            vals = [v for v in row if v is not None and v != ""]
            if len(vals) < 2:
                continue
            a, b = vals[0], vals[1]
            if all(isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) for v in (a, b)):
                pts.append((_to_mm(_dec(a), KIND_CM), _dec(b)))
        return pts
    finally:
        wb.close()


def load_points(path, kind: str = KIND_CM) -> list[Point]:
    """Точки (мм, л) из файла. .xlsx определяется по расширению."""
    path = Path(path)
    if path.suffix.lower() == ".xlsx" or kind == KIND_XLSX:
        pts = _xlsx_pairs(path)
    else:
        pts = _txt_pairs(path, kind)
    if len(pts) < 2:
        raise CalibrationError("в файле меньше двух точек градуировки")
    return pts


def _fmt(v: Decimal) -> str:
    return format(Decimal(v).quantize(_L).normalize(), "f")


def _write_txt(path, head: str, rows: list[tuple[str, str]]) -> None:
    lines = ([head] if head else []) + [f"{a}\t{b}" for a, b in rows]
    Path(path).write_bytes(("\r\n".join(lines) + "\r\n").encode("cp1251"))


def save_txt_cm(path, tank_number: int, points) -> None:
    """Текст: «Резервуар N», затем «см<TAB>литры»; cp1251, CRLF."""
    _write_txt(path, f"Резервуар {tank_number}", [(_fmt(Decimal(h) / 10), _fmt(v)) for h, v in points])


def save_txt_struna(path, points) -> None:
    """Струна+: «мм<TAB>литры», без шапки."""
    _write_txt(path, "", [(str(int(h)), _fmt(v)) for h, v in points])


def _num(v: Decimal):
    return int(v) if v == v.to_integral_value() else float(v)


def save_xlsx(path, tables: list[dict]) -> None:
    """По листу «Резервуар N» на каждую таблицу: dict(number, fuel, points, file)."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    stamp = datetime.now().strftime("%d.%m.%Y %H:%M")
    for t in tables:
        ws = wb.create_sheet(f"Резервуар {t['number']}")
        ws.append([f"Резервуар {t['number']} · {t.get('fuel', '')}"])
        ws.append([f"Выгружено {stamp} · файл {t.get('file') or '—'}"])
        ws.append(["Уровень, см", "Объём, л"])
        for h, v in t["points"]:
            ws.append([_num(Decimal(h) / 10), _num(Decimal(v).quantize(_L))])
        ws.column_dimensions["A"].width = 14
        ws.column_dimensions["B"].width = 14
    wb.save(path)
