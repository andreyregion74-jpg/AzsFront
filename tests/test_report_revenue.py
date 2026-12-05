import unittest
from datetime import datetime
from decimal import Decimal as D

from azsfront.controller import Journal
from azsfront.reports.doc import Table, Text
from azsfront.reports.html_out import to_html
from azsfront.reports.period import Ctx, make_period
from azsfront.reports.revenue import TITLE, revenue_doc
from azsfront.reports.shift_report import shift_report
from azsfront.shift.journal import ShiftJournal
from azsfront.shift.model import CashMovement

NOW = datetime(2026, 10, 23, 12, 0, 0)
CFG = {"payments": {"Наличные": {"kind": "cash", "default": True}, "Карта": {"kind": "cashless"},
                    "технологический отпуск": {"kind": "cash", "tech": True}}}


def put(j, finished, payment, volume, amount, fuel="АИ-95"):
    with j.lock:
        j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment)"
                     " VALUES (?,?,?,?,?,?,?,?)", (finished, finished, 1, 1, fuel, volume, amount, payment))
        j.db.commit()


def tables(d):
    return [s for s in d.sections if isinstance(s, Table)]


class RevenueTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)
        self.ctx = Ctx(self.j, self.sj, CFG, NOW, "АЗС Тест", "Иванов")

    def shift(self, day, close=True):
        s = self.sj.open("Иванов", "1", f"2026-10-{day:02d}T08:00:00")
        if close:
            s = self.sj.close(s.id, "Иванов", "1", f"2026-10-{day:02d}T20:00:00", True, day)
        return s

    def three(self):
        for day in (20, 21, 22):
            s = self.shift(day)
            put(self.j, f"2026-10-{day:02d}T10:00:00", "Наличные", "6.00", "300.00")
            put(self.j, f"2026-10-{day:02d}T11:00:00", "Карта", "4.00", "200.00")
            if day != 21:
                self.sj.save_cash(s.id, CashMovement(extra=D("10"), cash_in=D("5"), to_bank=D("100"), saved_at="x"))

    def test_three_shifts_middle_without_cash(self):     # Review Focus 2
        self.three()
        d = revenue_doc(self.ctx, make_period(self.sj, 1, 3, NOW))
        t = tables(d)[0]
        self.assertTrue(t.rows[1].alarm)
        self.assertFalse(t.rows[0].alarm)
        self.assertEqual(t.rows[1].values[6:], [None] * 5)
        self.assertEqual(t.rows[1].values[4], D("300.00"))
        self.assertEqual(t.total.values[4], D("900.00"))
        self.assertEqual(t.total.values[5], D("600.00"))
        self.assertEqual(t.total.values[6], D("20"))                  # доп. выручка только у 1 и 3
        self.assertEqual(t.total.values[-1], t.rows[2].values[-1])
        self.assertIn("Не введено движение наличных: смены № 2", to_html(d))

    def test_total_no_movement_anywhere_dashes(self):
        self.shift(20)
        put(self.j, "2026-10-20T10:00:00", "Наличные", "6.00", "300.00")
        t = tables(revenue_doc(self.ctx, make_period(self.sj, 1, 1, NOW)))[0]
        self.assertEqual(t.total.values[:4], ["Итого", "", "", ""])
        self.assertEqual(t.total.values[4], D("300.00"))
        self.assertEqual(t.total.values[6:], [None] * 5)
        self.assertFalse(t.total.alarm)

    def test_total_partial_movement_alarm(self):
        self.three()
        t = tables(revenue_doc(self.ctx, make_period(self.sj, 1, 3, NOW)))[0]
        self.assertTrue(t.total.alarm)
        self.assertEqual(t.total.values[6], D("20"))
        self.assertIn("font-weight:bold;color:#c00", to_html(revenue_doc(self.ctx, make_period(self.sj, 1, 3, NOW))))

    def test_total_full_movement_no_alarm(self):
        s = self.shift(20)
        self.sj.save_cash(s.id, CashMovement(extra=D("10"), saved_at="x"))
        t = tables(revenue_doc(self.ctx, make_period(self.sj, 1, 1, NOW)))[0]
        self.assertFalse(t.total.alarm)
        self.assertEqual(t.total.values[6], D("10"))

    def test_open_shift_closed_dash(self):              # Review Focus 1
        self.sj.save_cash(self.shift(20).id, CashMovement(saved_at="x"))
        s = self.shift(21, close=False)
        put(self.j, "2026-10-21T09:00:00", "Наличные", "1.00", "50.00")
        put(self.j, "2026-10-23T11:00:00", "Наличные", "2.00", "100.00")      # до NOW
        put(self.j, "2026-10-23T13:00:00", "Наличные", "9.00", "450.00")      # после NOW
        self.sj.save_cash(s.id, CashMovement(saved_at="x"))
        d = revenue_doc(self.ctx, make_period(self.sj, 1, 2, NOW))
        t = tables(d)[0]
        self.assertIsNone(t.rows[1].values[2])
        self.assertEqual(t.rows[1].values[4], D("150.00"))
        self.assertIn("—</td>", to_html(d))
        self.assertIn("23.10.2026 12:00", to_html(d))
        self.assertNotIn("Не введено движение", to_html(d))

    def test_by_basis_totals(self):
        self.three()
        put(self.j, "2026-10-21T12:00:00", "технологический отпуск", "2.50", "0.00", fuel="ДТ")
        d = revenue_doc(self.ctx, make_period(self.sj, 1, 3, NOW))
        t = tables(d)[1]
        self.assertEqual([r.values for r in t.rows],
                         [["Карта", D("12.00"), D("600.00"), D("0")], ["Наличные", D("18.00"), D("900.00"), D("0")],
                          ["технологический отпуск", D("2.50"), D("0.00"), D("0")]])
        self.assertEqual(t.total.values, ["Итого", D("32.50"), D("1500.00"), D("0")])
        self.assertIn("Наливы вне смен: 0, 0,00 л", to_html(d))

    def test_outside_and_names(self):
        self.shift(20)
        self.shift(22)
        put(self.j, "2026-10-21T01:00:00", "Наличные", "7.00", "350.00")
        d = revenue_doc(self.ctx, make_period(self.sj, 1, 2, NOW))
        self.assertIn("Наливы вне смен: 1, 7,00 л", to_html(d))
        self.assertEqual(d.title, TITLE)
        self.assertIn("Выручка и наличные №1–2", d.file_stem)
        self.assertTrue(any(isinstance(s, Text) for s in d.sections))

    def test_matches_shift_report(self):
        s = self.shift(20)
        put(self.j, "2026-10-20T10:00:00", "Наличные", "6.00", "300.00")
        put(self.j, "2026-10-20T11:00:00", "Карта", "4.00", "200.00")
        self.sj.save_cash(s.id, CashMovement(extra=D("10"), cash_in=D("5"), to_bank=D("100"),
                                              to_office=D("20"), saved_at="x"))
        c = shift_report(self.sj, self.j, CFG, self.sj.get(s.id), NOW).cash
        r = tables(revenue_doc(self.ctx, make_period(self.sj, 1, 1, NOW)))[0].rows[0].values
        self.assertEqual(r[4:], [c.fuel_cash, c.cashless, c.extra, c.cash_in, c.revenue, c.to_bank + c.to_office,
                                 c.to_next])                     # инкассация — одной суммой

    def test_previous_outside_period_feeds_to_next(self):
        a = self.shift(20)
        put(self.j, "2026-10-20T10:00:00", "Наличные", "6.00", "300.00")
        self.sj.save_cash(a.id, CashMovement(saved_at="x"))
        b = self.shift(21)
        self.sj.save_cash(b.id, CashMovement(saved_at="x"))
        c = shift_report(self.sj, self.j, CFG, self.sj.get(b.id), NOW).cash
        r = tables(revenue_doc(self.ctx, make_period(self.sj, 2, 2, NOW)))[0].rows[0].values
        self.assertEqual(r[-1], c.to_next)
        self.assertEqual(r[-1], D("300.00"))
