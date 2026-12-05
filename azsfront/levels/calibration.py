"""Градуировочная таблица резервуара: пересчёт уровень ↔ объём и проверка. Без Qt."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

Point = tuple[int, Decimal]
_L = Decimal("0.001")
_MM = Decimal("0.1")


class CalibrationError(ValueError):
    """Градуировка не годится для расчёта."""


@dataclass(frozen=True)
class Remark:
    row: int                 # номер точки в таблице, с 1
    level_mm: int | None
    kind: str                # "error" | "warning"
    text: str


def points_from_config(raw: list) -> list[Point]:
    """[[мм, л], …] из config.json → [(мм, Decimal)]."""
    return [(int(p[0]), Decimal(str(p[1]))) for p in raw]


def points_to_config(points) -> list[list]:
    """Объём — int, если целый, иначе float до 3 знаков."""
    out = []
    for h, v in points:
        v = Decimal(v).quantize(_L)
        out.append([int(h), int(v) if v == v.to_integral_value() else float(str(v.normalize()))])
    return out


def _n(x, places: int = 3) -> str:
    """Число в тексте замечания — как везде в программе («11 563», «1,5»)."""
    from ..ui.postmodel import fmt_number          # модуль без Qt; импорт здесь — без цикла при загрузке
    return fmt_number(Decimal(str(x)), places)


def check(points, capacity: Decimal | None = None, height_mm: Decimal | None = None) -> list[Remark]:
    """Ошибки (расчёт невозможен) и предупреждения (скорее всего опечатка)."""
    pts = list(points)
    res: list[Remark] = []
    if len(pts) < 2:
        return [Remark(1, pts[0][0] if pts else None, "error", "В таблице меньше двух точек")]
    for i in range(1, len(pts)):
        (h0, v0), (h1, v1) = pts[i - 1], pts[i]
        if h1 == h0:
            res.append(Remark(i + 1, h1, "error", f"Уровень {h1} мм повторяется"))
        elif h1 < h0:
            res.append(Remark(i + 1, h1, "error", f"Уровень {h1} мм не растёт (до этого {h0} мм)"))
        if v1 < v0:
            res.append(Remark(i + 1, h1, "error", f"Объём уменьшается: {_n(v1)} л после {_n(v0)} л"))
    if any(r.kind == "error" for r in res):
        return res
    steps = [pts[i + 1][0] - pts[i][0] for i in range(len(pts) - 1)]
    common = Counter(steps).most_common(1)[0][0]
    for i, s in enumerate(steps):
        if s != common:
            res.append(Remark(i + 2, pts[i + 1][0], "warning", f"Нестандартный шаг уровня {s} мм, обычно {common} мм"))
    # прирост «литров на см» по шагам; скачок против обоих соседей
    gain = [(pts[i + 1][1] - pts[i][1]) / (pts[i + 1][0] - pts[i][0]) * 10 for i in range(len(pts) - 1)]
    for i in range(1, len(gain) - 1):
        a, b, c = gain[i - 1], gain[i], gain[i + 1]
        if a > 0 and c > 0 and (b > 2 * max(a, c) or b < min(a, c) / 2):
            res.append(Remark(i + 2, pts[i + 1][0], "warning",
                              f"Резкий скачок прироста: {_n(b, 1)} л на см при соседних {_n(a, 1)} и {_n(c, 1)}"))
    if pts[0][0] == 0 and pts[0][1] != 0:
        res.append(Remark(1, 0, "warning", f"Объём при нулевом уровне {_n(pts[0][1])} л, ожидается 0"))
    top_h, top_v = pts[-1]
    if capacity and capacity > 0 and abs(top_v - capacity) / capacity > Decimal("0.05"):
        res.append(Remark(len(pts), top_h, "warning",
                          f"Максимум таблицы {_n(top_v)} л расходится с ёмкостью {_n(capacity)} л более чем на 5 %"))
    if height_mm and height_mm > 0 and top_h > height_mm:
        res.append(Remark(len(pts), top_h, "warning",
                          f"Максимальный уровень {_n(top_h)} мм выше высоты резервуара {_n(height_mm)} мм"))
    return res


class Calibration:
    """Линейная интерполяция по таблице (мм → л), всё в Decimal."""

    def __init__(self, points):
        pts = [(int(h), Decimal(v)) for h, v in points]
        for r in check(pts):
            if r.kind == "error":
                raise CalibrationError(r.text)
        self.points = pts
        self._h = [h for h, _ in pts]
        self._v = [v for _, v in pts]
        self.max_level_mm = pts[-1][0]
        self.max_volume = pts[-1][1]

    @classmethod
    def from_tank(cls, tank: dict) -> "Calibration | None":
        raw = (tank.get("calibration") or {}).get("points")
        return cls(points_from_config(raw)) if raw else None

    def volume(self, level_mm) -> tuple[Decimal, bool]:
        """(литры, вне таблицы). Вне таблицы — крайнее значение."""
        x = Decimal(level_mm)
        if x < self._h[0]:
            return self._v[0].quantize(_L), True
        if x > self._h[-1]:
            return self._v[-1].quantize(_L), True
        i = bisect_right(self._h, x)
        if i >= len(self._h):
            return self._v[-1].quantize(_L), False
        h0, h1, v0, v1 = self._h[i - 1], self._h[i], self._v[i - 1], self._v[i]
        return (v0 + (v1 - v0) * (x - h0) / (h1 - h0)).quantize(_L), False

    def level(self, volume_l) -> tuple[Decimal, bool]:
        """(мм, вне таблицы). Вне таблицы — крайний уровень."""
        v = Decimal(volume_l)
        if v < self._v[0]:
            return Decimal(self._h[0]).quantize(_MM), True
        if v > self._v[-1]:
            return Decimal(self._h[-1]).quantize(_MM), True
        i = bisect_left(self._v, v)
        if self._v[i] == v:
            return Decimal(self._h[i]).quantize(_MM), False
        h0, h1, v0, v1 = self._h[i - 1], self._h[i], self._v[i - 1], self._v[i]
        return (h0 + (h1 - h0) * (v - v0) / (v1 - v0)).quantize(_MM), False


def cylinder_points(capacity_l: Decimal, diameter_mm: int, step_mm: int = 10) -> list[Point]:
    """Градуировка горизонтального цилиндра (для демо и тестов). float только внутри."""
    r = diameter_mm / 2
    area = lambda h: r * r * math.acos(max(-1.0, min(1.0, (r - h) / r))) \
        - (r - h) * math.sqrt(max(0.0, 2 * r * h - h * h))
    length = float(capacity_l) / area(diameter_mm)
    levels = list(range(0, diameter_mm, step_mm)) + [diameter_mm]
    return [(h, Decimal(str(round(length * area(h), 1)))) for h in levels]
