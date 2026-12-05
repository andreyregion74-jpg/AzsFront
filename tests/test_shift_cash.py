import unittest
from decimal import Decimal as D

from azsfront.bases import shift_settings
from azsfront.controller import Journal
from azsfront.shift.cash import CashSummary, cash_summary, prev_to_next, to_next_of, validate
from azsfront.shift.journal import ShiftJournal
from azsfront.shift.model import CashMovement

CFG = {"payments": {"Наличные": {"kind": "cash", "default": True},
                    "Карта": {"kind": "cashless"},
                    "Техотпуск": {"kind": "cash", "tech": True}}}


def fill(payment, amount):
    return {"payment": payment, "amount": amount}


class CashTest(unittest.TestCase):
    def test_fuel_cash_only_cash_bases(self):
        fills = [fill("Наличные", "882.60"), fill("Карта", "500.00"), fill("Техотпуск", "300.00"),
                 fill("", "100.00"), fill("Неизвестное", "50.00")]
        s = cash_summary(CFG, fills, D(0), None)
        self.assertEqual(s.fuel_cash, D("882.60"))
        self.assertEqual(s.cashless, D("500.00"))
        self.assertEqual(s.revenue, D("882.60"))

    def test_accepted_from_prev(self):
        j = Journal(":memory:")
        self.addCleanup(j.close)
        sj = ShiftJournal(j)
        a = sj.open("И", "1", "2026-10-21T08:00:00")
        with j.lock:
            j.db.execute("INSERT INTO fills (finished, pump, nozzle, volume, amount, payment) VALUES"
                         " ('2026-10-21T09:00:00',1,1,'10','508.90','Наличные')")
            j.db.commit()
        sj.close(a.id, "И", "1", "2026-10-21T20:00:00", False, None)
        self.assertEqual(prev_to_next(sj, CFG, j), D("508.90"))
        sj.save_cash(a.id, CashMovement(accepted_from_prev=D(0), to_bank=D("8.90"), saved_at="x"))
        self.assertEqual(to_next_of(sj, CFG, j, a), D("500.00"))
        self.assertEqual(prev_to_next(sj, CFG, j), D("500.00"))
        b = sj.open("П", "2", "2026-10-21T20:05:00")
        sj.close(b.id, "П", "2", "2026-10-22T08:00:00", False, None)    # без записи — переносит остаток
        self.assertEqual(prev_to_next(sj, CFG, j), D("500.00"))

    def test_no_closed_is_zero(self):
        j = Journal(":memory:")
        self.addCleanup(j.close)
        self.assertEqual(prev_to_next(ShiftJournal(j), CFG, j), D(0))

    def test_formula(self):
        mv = CashMovement(to_office=D("18000"))
        s = cash_summary(CFG, [fill("Наличные", "18508.90")], D(0), mv)
        self.assertIsInstance(s, CashSummary)
        self.assertEqual((s.revenue, s.received, s.to_next), (D("18508.90"), D("18508.90"), D("508.90")))
        s = cash_summary(CFG, [fill("Наличные", "100")], D("50"), CashMovement(extra=D("5"), cash_in=D("10"),
                                                                              to_bank=D("20")))
        self.assertEqual((s.accepted_from_prev, s.revenue, s.received, s.to_next),
                         (D("50"), D("105"), D("165"), D("145")))

    def test_validate_negative(self):
        s = cash_summary(CFG, [fill("Наличные", "100")], D(0), CashMovement(to_office=D("200")))
        self.assertEqual(validate(CashMovement(to_office=D("200")), s), "Сдано больше, чем поступило")
        self.assertEqual(validate(CashMovement(extra=D("-1")), s), "Суммы не могут быть отрицательными")
        ok = CashMovement(to_office=D("100"))
        self.assertEqual(validate(ok, cash_summary(CFG, [fill("Наличные", "100")], D(0), ok)), "")

    def test_defaults(self):
        self.assertEqual(shift_settings({}), {"counter_tolerance": D("0.1"), "cash_required": True,
                                              "reports_dir": "data/reports"})
        got = shift_settings({"shift": {"counter_tolerance": "0.5", "cash_required": False}})
        self.assertEqual((got["counter_tolerance"], got["cash_required"]), (D("0.5"), False))


if __name__ == "__main__":
    unittest.main()
