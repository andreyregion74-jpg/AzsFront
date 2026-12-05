"""Структура Doc и вывод в HTML."""
import unittest
import tempfile
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

import openpyxl

from azsfront.reports.doc import (DATETIME, GROUP, LITERS, MONEY, SUBTOTAL, Col, Doc, Heading, Row, Table, Text, cell_text,
                                  head_lines, is_wide)
from azsfront.reports.html_out import BAND, to_html
from azsfront.reports.xlsx_out import save_xlsx


class DocHtmlTest(unittest.TestCase):
    def doc(self):
        t = Table([Col("Топливо"), Col("Литры", LITERS), Col("Сумма, ₽", MONEY)],
                  [Row(["АИ-95 <x>", D("10.5"), D("650")]), Row(["АИ-92", None, D("1")], alarm=True)],
                  total=Row(["Итого", D("10.5"), D("651")]))
        return Doc("Отчёт & Ко", ["АЗС: <1>"], [Heading("Раздел"), t, Text(["Смену сдал ____________"])], "x")

    def test_escape_and_formats(self):
        h = to_html(self.doc())
        for s in ("Отчёт &amp; Ко", "&lt;1&gt;", "АИ-95 &lt;x&gt;", "10,50", "650,00", "—", "Смену сдал"):
            self.assertIn(s, h)

    def test_alarm_red_total_bold(self):
        h = to_html(self.doc())
        self.assertIn("color:#c00", h)
        self.assertRegex(h, r"<b>Итого</b>|font-weight:bold")

    def test_is_wide(self):
        def table(n):
            return Table([Col(str(i)) for i in range(n)], [])
        self.assertFalse(is_wide(Doc("T", [], [table(8), Text(["x"])], "x")))
        self.assertTrue(is_wide(Doc("T", [], [table(3), table(9)], "x")))
        self.assertTrue(is_wide(Doc("T", [], [table(2)], "x", landscape=True)))

    def test_numbers_and_dates_nowrap(self):
        d = Doc("T", [], [Table([Col("Когда", DATETIME), Col("₽", MONEY), Col("Кто")],
                                [Row([datetime(2026, 10, 1, 8, 0), D("1234.00"), "Иван Иванов"])])], "x")
        h = to_html(d)
        self.assertIn("<td nowrap>01.10.2026 08:00</td>", h)
        self.assertIn("<td align='right' nowrap>", h)
        self.assertIn("<td>Иван Иванов</td>", h)

    def test_cell_text(self):
        self.assertEqual(cell_text(None, MONEY), "—")
        self.assertEqual(cell_text("2026-10-21T09:05:00", DATETIME), "21.10.2026 09:05")
        self.assertEqual(cell_text(datetime(2026, 10, 21, 9, 5), DATETIME), "21.10.2026 09:05")
        self.assertEqual(cell_text("ИТОГО", DATETIME), "ИТОГО")      # подпись итога в колонке дат

    def test_head_lines(self):
        self.assertEqual(head_lines("А", "Смена № 1", "р", "", datetime(2026, 1, 1)), ["АЗС: А", "Смена № 1", "р"])
        self.assertEqual(head_lines("А", "", "р", "Иванов", datetime(2026, 1, 2, 3, 4))[-1],
                         "Сформировал: Иванов, 02.01.2026 03:04")

    def test_group_row_spans_table(self):
        t = Table([Col("А"), Col("Б", LITERS), Col("В", MONEY)], [Row(["АИ-92", None, None], kind=GROUP)])
        h = to_html(Doc("T", [], [t], "x"))
        self.assertIn("<tr><td colspan='3'><b>АИ-92</b></td></tr>", h)
        self.assertNotIn("—", h)

    def test_subtotal_bold(self):
        t = Table([Col("А"), Col("Б", MONEY)], [Row(["Итого", D("1")], kind=SUBTOTAL)])
        self.assertIn("<tr style='font-weight:bold'>", to_html(Doc("T", [], [t], "x")))

    def test_portrait_overrides_wide(self):
        t = Table([Col(str(i)) for i in range(11)], [])
        self.assertFalse(is_wide(Doc("T", [], [t], "x", portrait=True)))
        self.assertTrue(is_wide(Doc("T", [], [t], "x", landscape=True, portrait=True)))

    def test_compact_pt_sizes(self):
        t = Table([Col("А")], [Row(["x"])])
        h = to_html(Doc("T", [], [Heading("Раздел"), t], "x", compact=True))
        for s in ("font-size:8pt", "cellpadding='0'", "width='100%'", f"<th align='left' nowrap style='font-size:7.5pt;background:{BAND}'>",
                  "<td style='font-size:7.5pt'>", "<h3 style='font-size:7.5pt;margin-top:3pt;margin-bottom:1pt'>"):
            self.assertIn(s, h)
        h = to_html(Doc("T", [], [t], "x"))
        self.assertIn("cellpadding='4'", h)
        self.assertNotIn("8pt", h)
        self.assertNotIn("width='100%'", h)

    def test_compact_no_grid_and_no_dashes(self):
        """Компактный вид (сменный отчёт): без сетки, шапка и группы — серой полосой, пустое значение — пусто."""
        t = Table([Col("А"), Col("Б", LITERS)], [Row(["АИ-92", None], kind=GROUP), Row(["x", None])])
        h = to_html(Doc("T", [], [t], "x", compact=True))
        self.assertIn("<table border='0'", h)
        self.assertIn(f"<th align='left' nowrap style='font-size:7.5pt;background:{BAND}'>", h)
        self.assertIn(f"<th align='right' nowrap style='font-size:7.5pt;background:{BAND}'>&nbsp;Б&nbsp;</th>", h)
        self.assertIn(f"<td colspan='2' style='font-size:7.5pt;background:{BAND}'><b>АИ-92</b></td>", h)
        self.assertNotIn("—", h)
        self.assertIn("color:#000;background-color:#fff", h)                # «лист» и в тёмной теме
        self.assertNotIn("color:#000", to_html(Doc("T", [], [t], "x")))
        self.assertIn("border='1'", to_html(Doc("T", [], [t], "x")))     # обычные отчёты — с сеткой и «—»
        self.assertIn("—", to_html(Doc("T", [], [t], "x")))

    def test_xlsx_compact_no_dashes(self):
        t = Table([Col("А"), Col("Б", LITERS)], [Row(["x", None])])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.xlsx"
            save_xlsx(Doc("T", [], [t], "x", compact=True), p)
            ws = openpyxl.load_workbook(p).active
        row = next(c.row for c in ws["A"] if c.value == "x")
        self.assertIsNone(ws.cell(row=row, column=2).value)

    def test_xlsx_group_and_subtotal(self):
        t = Table([Col("А"), Col("Б", MONEY)], [Row(["АИ-92", None], kind=GROUP),
                                                Row(["Итого", D("1.5")], kind=SUBTOTAL)])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.xlsx"
            save_xlsx(Doc("T", [], [t], "x"), p)
            ws = openpyxl.load_workbook(p).active
        rows = {c.value: c for c in ws["A"] if c.value in ("АИ-92", "Итого")}
        self.assertEqual(rows["АИ-92"].value, "АИ-92")
        self.assertTrue(rows["АИ-92"].font.bold)
        self.assertIsNone(ws.cell(row=rows["АИ-92"].row, column=2).value)
        self.assertTrue(rows["Итого"].font.bold)
        num = ws.cell(row=rows["Итого"].row, column=2)
        self.assertIsInstance(num.value, float)
        self.assertTrue(num.font.bold)


if __name__ == "__main__":
    unittest.main()
