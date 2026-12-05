import unittest
from datetime import datetime
from decimal import Decimal as D

from azsfront.controller import Journal
from azsfront.kassa.journal import ERROR, PRINTED, ReceiptJournal
from azsfront.reports.period import Ctx, fills_in, make_period, outside
from azsfront.shift.journal import ShiftJournal

NOW = datetime(2026, 10, 23, 12, 0, 0)


def put(j, finished, volume):
    with j.lock:
        j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment)"
                     " VALUES (?,?,?,?,?,?,?,?)", (finished, finished, 1, 1, "АИ-95", volume, "0", "Наличные"))
        j.db.commit()


class PeriodTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)
        for day in (20, 21):                    # смены 1 и 2 закрыты, 3 открыта
            s = self.sj.open("И", "1", f"2026-10-{day}T08:00:00")
            self.sj.close(s.id, "И", "1", f"2026-10-{day}T20:00:00", True, 1)
        self.sj.open("И", "1", "2026-10-22T08:00:00")

    def test_single_and_range_and_swap(self):
        p = make_period(self.sj, 3, 1, NOW)
        self.assertEqual([s.number for s in p.shifts], [1, 2, 3])
        self.assertEqual((p.first.number, p.last.number), (1, 3))
        self.assertEqual(p.start, datetime(2026, 10, 20, 8))
        self.assertEqual(p.end, NOW)
        self.assertEqual(p.label, "Смены № 1–3")
        self.assertEqual(p.range_text, "20.10.2026 08:00 — 23.10.2026 12:00")
        one = make_period(self.sj, 2, 2, NOW)
        self.assertEqual(one.label, "Смена № 2")
        self.assertEqual(one.end, datetime(2026, 10, 21, 20))

    def test_fills_in_skips_gaps_and_outside_counts_them(self):
        put(self.j, "2026-10-20T10:00:00", "5.00")
        put(self.j, "2026-10-21T01:00:00", "7.00")      # между сменами 1 и 2
        put(self.j, "2026-10-21T10:00:00", "3.00")
        p = make_period(self.sj, 1, 2, NOW)
        self.assertEqual(len(fills_in(self.j, p, NOW)), 2)
        self.assertEqual(outside(self.j, p), (1, D("7.00")))

    def test_outside_none_volume_is_zero_and_edges_excluded(self):
        put(self.j, "2026-10-20T20:00:00", "9.00")      # ровно закрытие смены 1 — внутри смены
        put(self.j, "2026-10-21T08:00:00", "9.00")      # ровно открытие смены 2 — внутри смены
        put(self.j, "2026-10-21T02:00:00", None)
        self.assertEqual(outside(self.j, make_period(self.sj, 1, 2, NOW)), (1, D(0)))
        self.assertEqual(outside(self.j, make_period(self.sj, 2, 2, NOW)), (0, D(0)))

    def test_fills_in_open_last_shift_until_now(self):
        put(self.j, "2026-10-22T09:00:00", "4.00")
        put(self.j, "2026-10-23T13:00:00", "4.00")      # после now
        self.assertEqual(len(fills_in(self.j, make_period(self.sj, 3, 3, NOW), NOW)), 1)

    def test_ctx(self):
        c = Ctx(self.j, self.sj, {}, NOW, "АЗС")
        self.assertEqual(c.by, "")


class StatesByFillTest(unittest.TestCase):
    def test_last_receipt_wins_unknown_absent_empty(self):
        j = Journal(":memory:")
        self.addCleanup(j.close)
        rj = ReceiptJournal(j)
        rj.add(10, 1, "Наличные", D("1"), ERROR)
        rj.add(10, 1, "Наличные", D("1"), PRINTED)
        rj.add(11, 1, "Наличные", D("1"), ERROR)
        self.assertEqual(rj.states_by_fill([10, 11, 99]), {10: PRINTED, 11: ERROR})
        self.assertEqual(rj.states_by_fill([]), {})


if __name__ == "__main__":
    unittest.main()
