"""Вывод Doc в HTML (стиль сменного отчёта). Без Qt."""
from __future__ import annotations

import html as _html

from .doc import DATETIME, GROUP, NUMERIC_KINDS, SUBTOTAL, Doc, Heading, Table, Text, cell_text

_e = _html.escape


_TD = "font-size:7.5pt"       # compact: Qt rich text не всегда применяет <style>, размеры — inline
BAND = "#e8e8e8"                 # compact: шапка и строки-группы — серой полосой вместо сетки


def _th_align(col, compact: bool) -> str:
    """compact: заголовок над числами — вправо, над текстом — влево (как значения под ним)."""
    if not compact:
        return ""
    return " align='right'" if col.kind in NUMERIC_KINDS else " align='left'"


def _table(t: Table, compact: bool = False) -> str:
    th_attr = f" nowrap style='{_TD};background:{BAND}'" if compact else ""
    gap = "&nbsp;" if compact else ""               # compact: без отступов ячеек заголовки не слипаются
    th = "".join(f"<th{_th_align(c, compact)}{th_attr}>{gap}{_e(c.title)}{gap}</th>" for c in t.cols)
    rows = []
    for r in t.rows:
        if r.kind == GROUP:
            text = _e(cell_text(r.values[0], t.cols[0].kind)) if r.values else ""
            td = f" style='{_TD};background:{BAND}'" if compact else ""
            rows.append(f"<tr><td colspan='{len(t.cols)}'{td}><b>{text}</b></td></tr>")
            continue
        if r.kind == SUBTOTAL:
            color = ";color:#c00" if r.alarm else ""
            rows.append(f"<tr style='font-weight:bold{color}'>{_cells(t, r, True, compact)}</tr>")
            continue
        style = " style='color:#c00'" if r.alarm else ""
        rows.append(f"<tr{style}>{_cells(t, r, False, compact)}</tr>")
    if t.total is not None:
        color = ";color:#c00" if t.total.alarm else ""
        rows.append(f"<tr style='font-weight:bold{color}'>{_cells(t, t.total, True, compact)}</tr>")
    attrs = ("border='0' cellspacing='0' cellpadding='0' width='100%'" if compact
             else "border='1' cellspacing='0' cellpadding='4'")
    return f"<table {attrs}><tr>{th}</tr>{''.join(rows)}</table>"


def _cells(t: Table, row, bold: bool = False, compact: bool = False) -> str:
    out = []
    for col, v in zip(t.cols, row.values):
        txt = "" if compact and v is None else _e(cell_text(v, col.kind))    # compact: нет значения — пусто
        if bold:
            txt = f"<b>{txt}</b>"
        align = " align='right'" if col.kind in NUMERIC_KINDS else ""
        nowrap = " nowrap" if col.kind in NUMERIC_KINDS or col.kind == DATETIME else ""   # числа и даты не рвём
        st = f" style='{_TD}'" if compact else ""
        out.append(f"<td{align}{nowrap}{st}>{txt}</td>")
    return "".join(out)


def to_html(doc: Doc) -> str:
    _P = " style='font-size:8pt;margin:0 0 1pt'" if doc.compact else ""
    _H3 = " style='font-size:7.5pt;margin-top:3pt;margin-bottom:1pt'" if doc.compact else ""
    _H2 = " style='font-size:12pt;margin:0 0 2pt'" if doc.compact else ""
    body = [f"<h2{_H2}>{_e(doc.title)}</h2>"]
    if doc.head:
        body.append(f"<p{_P}>" + "<br>".join(_e(s) for s in doc.head) + "</p>")
    for s in doc.sections:
        if isinstance(s, Heading):
            body.append(f"<h3{_H3}>{_e(s.text)}</h3>")
        elif isinstance(s, Table):
            body.append(_table(s, doc.compact))
        elif isinstance(s, Text):
            body.extend(f"<p{_P}>{_e(line)}</p>" for line in s.lines)
    # compact: «лист бумаги» — чёрный текст на белом и в тёмной теме окна (серые полосы иначе не читаются)
    body_style = ("font-family:Segoe UI;font-size:8pt;color:#000;background-color:#fff" if doc.compact
                  else "font-family:Segoe UI")
    return (f"<html><head><meta charset='utf-8'><title>{_e(doc.title)}</title></head>"
            f"<body style='{body_style}'>{''.join(body)}</body></html>")
