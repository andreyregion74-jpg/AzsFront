"""Страница «Отчёты» окна «Смена»: список отчётов, отбор смен, права, предпросмотр, PDF / Excel, ошибки."""

import os
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from azsfront.controller import Journal  # noqa: E402
from azsfront.reports import catalog  # noqa: E402
from azsfront.reports.period import Ctx  # noqa: E402
from azsfront.shift.journal import ShiftJournal  # noqa: E402
from azsfront.shift.model import CounterReading  # noqa: E402
from azsfront.ui.reportspage import ReportsPage  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
NOW = datetime(2026, 10, 23, 12, 0, 0)
CFG = {"payments": {"Наличные": {"kind": "cash", "default": True}, "Карта": {"kind": "cashless"}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)
        for day in (20, 21):                                    # две закрытые смены и открытая
            s = self.sj.open("Иванов", "1", f"2026-10-{day}T08:00:00")
            self.sj.set_counters(s.id, "start", [CounterReading(1, 1, "АИ-95", D("100"))])
            self.sj.close(s.id, "Иванов", "1", f"2026-10-{day}T20:00:00", True, day)
        self.open = self.sj.open("Петров", "2", "2026-10-22T08:00:00")
        self.require_calls = 0
        self.require_answer = True
        self.saved = []
        orig = ReportsPage.__dict__["ask_save"]
        self.addCleanup(lambda: setattr(ReportsPage, "ask_save", orig))
        ReportsPage.ask_save = staticmethod(lambda parent, path, filt: Path(self.tmp) / path.name)

    def require(self):
        self.require_calls += 1
        return self.require_answer

    def page(self, can_past=True, folder=None):
        p = ReportsPage(lambda: Ctx(self.j, self.sj, CFG, NOW, "АЗС Тест", "Иванов"),
                        self.sj.all, lambda: self.sj.current() or self.sj.last_closed(),
                        lambda: folder or Path(self.tmp) / "reports", lambda: can_past, self.require,
                        lambda k, per, path: self.saved.append((k, per.last.id, path)))
        self.addCleanup(p.deleteLater)
        return p

    def ids(self, box):
        return [box.itemData(i) for i in range(box.count())]


class Lists(Base):
    def test_lists_and_single(self):
        p = self.page()
        p.open_report("shift")
        self.assertTrue(p.to_box.isHidden())
        self.assertIn("(открыта)", p.from_box.itemText(0))
        self.assertEqual(p.from_box.itemText(2), "№ 1 от 20.10.2026 08:00")
        self.assertEqual(self.ids(p.from_box), [3, 2, 1])               # новые сверху
        self.assertEqual(p.from_box.currentData(), 3)
        self.assertIn("Сменный отчёт", p.html())
        self.assertEqual(p.reports.currentItem().text(), "Сменный отчёт")
        p.open_report("revenue")
        self.assertFalse(p.to_box.isHidden())
        self.assertEqual(p.period().label, "Смена № 3")

    def test_reports_list_from_catalog(self):
        p = self.page()
        self.assertEqual([p.reports.item(i).text() for i in range(p.reports.count())],
                         [k.title for k in catalog.REPORTS])

    def test_pick_in_list_rebuilds(self):
        p = self.page()
        p.open_report("shift")
        p.reports.setCurrentRow(3)                                      # «Выручка и наличные»
        self.assertIn("Выручка", p.html())
        self.assertEqual(p.picked, "revenue")

    def test_period_choice(self):
        p = self.page()
        p.open_report("fuel_sales")
        p.from_box.setCurrentIndex(2)                                   # № 1 … № 3
        self.assertEqual(self.require_calls, 1)
        self.assertEqual(p.period().label, "Смены № 1–3")
        self.assertIn("Смены № 1–3", p.html())

    def test_single_to_follows_from(self):
        p = self.page()
        p.open_report("shift", self.sj.get(1))
        self.assertEqual((p.from_box.currentData(), p.to_box.currentData()), (1, 1))
        p.from_box.setCurrentIndex(1)
        self.assertEqual(p.to_box.currentData(), 2)
        self.assertIn("Сменный отчёт № 2", p.html())


class Rights(Base):
    def test_no_right_locked_and_denied_logged(self):
        p = self.page(can_past=False)
        p.open_report("fuel_sales")
        self.assertFalse(p.from_box.isEnabled())
        self.assertFalse(p.to_box.isEnabled())
        self.assertEqual(p.from_box.toolTip(), "Нет права: отчёты за прошлые смены")
        self.assertEqual(p.to_box.toolTip(), "Нет права: отчёты за прошлые смены")
        self.assertEqual((p.from_box.currentData(), p.to_box.currentData()), (3, 3))

    def test_with_right_require_false_reverts(self):
        p = self.page()
        p.open_report("fuel_sales")
        self.require_answer = False
        p.from_box.setCurrentIndex(1)
        self.assertEqual(self.require_calls, 1)
        self.assertEqual((p.from_box.currentData(), p.to_box.currentData()), (3, 3))
        self.assertEqual(p.period().label, "Смена № 3")

    def test_own_shift_no_question(self):
        p = self.page()
        p.open_report("fuel_sales")
        p.from_box.setCurrentIndex(0)
        self.assertEqual(self.require_calls, 0)

    def test_with_right_enabled(self):
        p = self.page()
        p.open_report("fuel_sales")
        self.assertTrue(p.from_box.isEnabled())
        self.assertEqual(p.from_box.toolTip(), "")


class Save(Base):
    def test_pdf_and_excel_saved(self):
        p = self.page()
        p.open_report("fuel_sales")
        p.btn_pdf.click()
        p.btn_excel.click()
        self.assertTrue(p.info_label.text().startswith("Сохранено: "))
        self.assertEqual(len(list(Path(self.tmp).glob("*.pdf"))), 1)
        self.assertEqual(len(list(Path(self.tmp).glob("*.xlsx"))), 1)
        self.assertEqual([(k, sid) for k, sid, _ in self.saved], [("fuel_sales", 3), ("fuel_sales", 3)])
        self.assertTrue(str(self.saved[1][2]).endswith(".xlsx"))

    def test_dialog_gets_default_path_and_filter(self):
        asked = []
        ReportsPage.ask_save = staticmethod(lambda parent, path, filt: asked.append((path, filt)))
        p = self.page()
        p.open_report("shift")
        p.btn_pdf.click()
        p.btn_excel.click()
        folder = Path(self.tmp) / "reports"
        self.assertTrue(folder.is_dir())                                # папка по умолчанию создана до окна
        self.assertEqual(asked[0][1], "PDF (*.pdf)")
        self.assertEqual(asked[1][1], "Excel (*.xlsx)")
        self.assertEqual(asked[0][0].parent, folder)
        self.assertTrue(asked[0][0].name.startswith("Сменный отчёт №3 22_10_2026 08_00 — "))
        self.assertTrue(asked[0][0].name.endswith(".pdf"))
        self.assertTrue(asked[1][0].name.endswith(".xlsx"))

    def test_cancel_dialog_nothing(self):
        ReportsPage.ask_save = staticmethod(lambda parent, path, filt: None)
        p = self.page()
        p.open_report("fuel_sales")
        p.btn_pdf.click()
        p.btn_excel.click()
        self.assertEqual(p.info_label.text(), "")
        self.assertEqual(self.saved, [])
        self.assertEqual(list(Path(self.tmp).glob("*.*")), [])

    def test_save_error_text(self):
        bad = Path(self.tmp) / "file"
        bad.write_text("x", encoding="utf-8")
        ReportsPage.ask_save = staticmethod(lambda parent, path, filt: bad / path.name)     # путь внутри файла
        p = self.page()
        p.open_report("fuel_sales")
        for b in (p.btn_pdf, p.btn_excel):
            b.click()
            self.assertTrue(p.info_label.text().startswith("Не сохранено: "), p.info_label.text())
        self.assertEqual(self.saved, [])
        self.assertTrue(p.btn_pdf.isEnabled())                          # страница работает дальше


class Errors(Base):
    def test_builder_error(self):
        def boom(ctx, period):
            raise RuntimeError("сломалось")
        p = self.page()
        p.open_report("fuel_sales")
        with mock.patch.dict(catalog.BY_KEY, {"revenue": replace(catalog.BY_KEY["revenue"], build=boom)}):
            p.open_report("revenue")
        self.assertEqual(p.info_label.text(), "Отчёт не построен: сломалось")
        self.assertEqual(p.html(), "")
        self.assertEqual(p.preview.toPlainText(), "")
        for b in (p.btn_print, p.btn_pdf, p.btn_excel):
            self.assertFalse(b.isEnabled())
        p.open_report("fuel_sales")                                     # снова строится — кнопки и строка в норме
        self.assertEqual(p.info_label.text(), "")
        self.assertTrue(p.btn_pdf.isEnabled())

    def test_shift_report_on_a4_sheet(self):
        """Сменный отчёт — листами A4 (как напечатается), остальные отчёты — текстом, как раньше."""
        p = self.page()
        p.open_report("shift")
        self.assertIs(p.view.currentWidget(), p.sheet)
        self.assertGreaterEqual(p.sheet.page_count(), 1)
        self.assertEqual(p.sheet.html(), p.html())
        p.open_report("fuel_sales")
        self.assertIs(p.view.currentWidget(), p.preview)
        self.assertNotEqual(p.preview.toPlainText(), "")

    def test_no_shifts(self):
        empty = Journal(":memory:")
        self.addCleanup(empty.close)
        self.sj = ShiftJournal(empty)
        p = self.page()
        p.open_report("fuel_sales")
        self.assertEqual(p.from_box.count(), 0)
        self.assertIsNone(p.period())
        self.assertFalse(p.btn_pdf.isEnabled())

    def test_escape_back(self):
        p = self.page()
        p.open_report("shift")
        got = []
        p.back.connect(lambda: got.append(1))
        QTest.keyClick(p, Qt.Key_Escape)
        self.assertEqual(got, [1])
        p.btn_back.click()
        self.assertEqual(got, [1, 1])


if __name__ == "__main__":
    unittest.main()
