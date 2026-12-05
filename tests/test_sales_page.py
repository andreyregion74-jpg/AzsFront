import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDateTime
from PySide6.QtTest import QTest

from tests.qt_app import qapp  # noqa: E402  (offscreen до импорта окон)

from azsfront.bases import load_bases  # noqa: E402
from azsfront.controller import Journal  # noqa: E402
from azsfront.ui.salespage import SalesPage  # noqa: E402

app = qapp()

CONFIG = {"station": "АЗС 1", "payments": {"Наличный расчет": {"kind": "cash"}, "VISA": {"kind": "cashless"}},
          "lines": [{"name": "л", "nozzles": [{"pump": 2, "number": 1, "fuel": "Аи-92"},
                                               {"pump": 4, "number": 1, "fuel": "Аи-92"},
                                               {"pump": 6, "number": 1, "fuel": "ДТ"}]}]}
FILLS = [("2026-10-30T09:00:00", 4, "Аи-92", "VISA", 0, ""),
         ("2026-10-30T10:00:00", 2, "Аи-92", "Наличный расчет", 0, ""),
         ("2026-10-30T11:00:00", 6, "ДТ", "Наличный расчет", 1, ""),
         ("2026-10-30T12:00:00", 4, "Аи-92", "Наличный расчет", 0, "1"),
         ("2026-10-29T10:00:00", 2, "Аи-92", "VISA", 0, "")]


class SalesPageTests(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        for t, p, fu, b, o, u in FILLS:
            self.j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, preset_kind, preset_value, "
                              "price, volume, amount, payment, overfill, underfilled) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (t, t, p, 1, fu, "литры", "10", "68.90", "10.00", "689.00", b, o, u))
        self.j.db.commit()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.page = SalesPage(self.j, CONFIG, load_bases(CONFIG), [],
                              (datetime(2026, 10, 30, 8, 0), datetime(2026, 10, 30, 21, 0)), "АЗС 1", "Иванов",
                              self.dir.name, now=datetime(2026, 10, 30, 21, 30))

    def bases_in_table(self):
        return [self.page.table.item(r, 1).text() for r in range(self.page.table.rowCount())]

    def test_shift_period_rows_and_total(self):
        self.assertTrue(self.page.by_shift.isChecked())
        self.assertEqual(self.page.table.rowCount(), 4)
        self.assertIn("Наливов: 4", self.page.total_label.text())

    def test_uncheck_cashless(self):
        self.page.cashless.setChecked(False)
        self.assertEqual(self.page.table.rowCount(), 3)
        self.assertNotIn("VISA", self.bases_in_table())

    def test_choice_and_reset(self):
        self.page.set_choice("pumps", {4})
        self.assertEqual({self.page.table.item(r, 2).text() for r in range(self.page.table.rowCount())}, {"4"})
        self.assertEqual(self.page.choice_edit["pumps"].text(), "4")
        self.page.reset_choice("pumps")
        self.assertEqual(self.page.table.rowCount(), 4)
        self.assertEqual(self.page.choice_edit["pumps"].text(), "[все]")

    def test_ask_pick_used_by_button(self):
        self.page.ask_pick = lambda title, values, chosen: {"VISA"}
        self.page.pick_button["bases"].click()
        self.assertEqual(self.bases_in_table(), ["VISA"])
        self.page.ask_pick = lambda title, values, chosen: None       # «Отмена»
        self.page.pick_button["bases"].click()
        self.assertEqual(self.bases_in_table(), ["VISA"])

    def test_overfill_and_sort(self):
        self.page.overfill.setChecked(True)
        self.assertEqual(self.page.table.rowCount(), 1)
        self.page.overfill.setChecked(False)
        self.page.sort.setCurrentIndex(self.page.sort.findData("pump"))
        self.assertEqual([self.page.table.item(r, 2).text() for r in range(4)], ["2", "4", "4", "6"])

    def test_period_reloads_and_swaps(self):
        self.assertFalse(self.page.start.isEnabled())
        self.page.by_period.setChecked(True)
        self.assertTrue(self.page.start.isEnabled())
        self.page.start.setDateTime(QDateTime(datetime(2026, 10, 30, 21, 0)))
        self.page.end.setDateTime(QDateTime(datetime(2026, 10, 29, 9, 0)))    # перепутаны
        self.assertEqual(self.page.table.rowCount(), 4)                         # не на каждый щелчок даты
        self.assertTrue(self.page.reload_timer.isActive())
        QTest.qWait(self.page.reload_timer.interval() + 300)
        self.assertEqual(self.page.table.rowCount(), 5)

    def test_read_error(self):
        self.j.close()
        self.page.by_period.setChecked(True)
        self.assertEqual(self.page.table.rowCount(), 0)
        self.assertTrue(self.page.info.text().startswith("Не удалось прочитать наливы:"))

    def test_without_shift_today(self):
        page = SalesPage(self.j, CONFIG, load_bases(CONFIG), [], None, "АЗС 1", "", self.dir.name,
                         now=datetime(2026, 10, 30, 21, 30))
        self.assertEqual(page.period(), (datetime(2026, 10, 30, 0, 0), datetime(2026, 10, 30, 21, 30)))
        self.assertEqual(page.table.rowCount(), 4)

    def test_save_pdf_excel(self):
        for path, ext in ((self.page.save_pdf(), ".pdf"), (self.page.save_excel(), ".xlsx")):
            self.assertIsNotNone(path)
            self.assertTrue(Path(path).exists())
            self.assertEqual(Path(path).suffix, ext)
        self.assertTrue(self.page.info.text().startswith("Сохранено:"))


if __name__ == "__main__":
    unittest.main()
