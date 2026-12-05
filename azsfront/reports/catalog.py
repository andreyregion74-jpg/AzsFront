"""Каталог отчётов: шесть видов с функциями построения `Doc` по контексту и периоду. Без Qt."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..bases import load_bases
from . import discounts, fuel_movement, fuel_sales, revenue
from .doc import Doc, Text, head_lines
from .files import stem
from .period import Ctx, Period
from .shift_report import shift_doc, shift_report
from .tech_act import TITLE as ACT_TITLE
from .tech_act import tech_act, tech_act_doc

SHIFT_TITLE = "Сменный отчёт"
NO_TECH_BASIS = "Основание технологического отпуска не задано"


@dataclass(frozen=True)
class ReportKind:
    key: str
    title: str
    single: bool            # только одна смена (без выбора периода)
    build: Callable[[Ctx, Period], Doc]


def _shift(ctx: Ctx, period: Period) -> Doc:
    """Сменный отчёт — по последней смене периода."""
    r = shift_report(ctx.sj, ctx.journal, ctx.config, period.last, ctx.now)
    return shift_doc(r, ctx.station, ctx.by, ctx.now, ctx.config)


def _act(ctx: Ctx, period: Period) -> Doc:
    name = next((b.name for b in load_bases(ctx.config) if b.tech), "")
    if not name:
        return Doc(ACT_TITLE, head_lines(ctx.station, period.label, period.range_text, ctx.by, ctx.now),
                   [Text([NO_TECH_BASIS])], stem(ACT_TITLE, period.first, period.last, ctx.now))
    act = tech_act(ctx.journal, name, period.start, period.end)
    return tech_act_doc(act, ctx.station, period=period, by=ctx.by, now=ctx.now)


REPORTS: list[ReportKind] = [
    ReportKind("shift", SHIFT_TITLE, True, _shift),
    ReportKind("fuel_sales", fuel_sales.TITLE, False, fuel_sales.fuel_sales_doc),
    ReportKind("fuel_movement", fuel_movement.TITLE, False, fuel_movement.fuel_movement_doc),
    ReportKind("revenue", revenue.TITLE, False, revenue.revenue_doc),
    ReportKind("tech_act", ACT_TITLE, False, _act),
    ReportKind("discounts", discounts.TITLE, False, discounts.discounts_doc),
]
BY_KEY: dict[str, ReportKind] = {k.key: k for k in REPORTS}
