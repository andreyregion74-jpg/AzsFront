import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from azsfront.controller import Journal
from azsfront.shift.journal import ShiftJournal, fills_of
from azsfront.shift.model import CashMovement, CounterReading, CLOSED, OPEN


def _fill(j: Journal, finished: str) -> None:
    with j.lock:
        j.db.execute("INSERT INTO fills (finished, pump, nozzle, volume) VALUES (?,1,1,'10')", (finished,))
        j.db.commit()


class ShiftJournalTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.s = ShiftJournal(self.j)

    def test_no_shifts_means_closed(self):
        self.assertIsNone(self.s.current())
        self.assertIsNone(self.s.last_closed())

    def test_open_close_numbers(self):
        a = self.s.open("Иванов", "123", "2026-10-21T08:00:00")
        self.assertEqual((a.number, a.state), (1, OPEN))
        self.assertTrue(a.is_open)
        c = self.s.close(a.id, "Иванов", "123", "2026-10-21T20:00:00", True, 55)
        self.assertEqual((c.state, c.z_done, c.z_shift), (CLOSED, True, 55))
        self.assertEqual(self.s.last_closed().id, a.id)
        b = self.s.open("Петров", "456", "2026-10-21T20:05:00")
        self.assertEqual(b.number, 2)
        self.assertEqual([x.number for x in self.s.all()], [2, 1])

    def test_open_strictly_after_previous_close(self):
        a = self.s.open("Иванов", "", "2026-10-21T08:00:00")
        self.s.close(a.id, "Иванов", "", "2026-10-21T20:00:00", False, None)
        b = self.s.open("Петров", "", "2026-10-21T20:00:00")          # та же секунда — на секунду позже
        self.assertEqual(b.opened_at, "2026-10-21T20:00:01")
        self.s.close(b.id, "Петров", "", "2026-10-21T21:00:00", False, None)
        c = self.s.open("Сидоров", "", "2026-10-21T20:30:00")         # часы отстали — тоже после закрытия
        self.assertEqual(c.opened_at, "2026-10-21T21:00:01")
        _fill(self.j, "2026-10-21T21:00:00")
        self.assertEqual(len(fills_of(self.j, self.s.get(b.id), "")), 1)
        self.assertEqual(fills_of(self.j, c, "2026-10-21T22:00:00"), [])

    def test_clear_end(self):
        a = self.s.open("Иванов", "", "2026-10-21T08:00:00")
        self.s.set_counters(a.id, "start", [CounterReading(1, 1, "АИ-92", Decimal("100"))])
        self.s.set_counters(a.id, "end", [CounterReading(1, 1, "АИ-92", Decimal("110"))])
        self.s.clear_end(a.id)
        row = self.s.counters(a.id)[0]
        self.assertEqual((row["start"], row["end"], row["end_source"]), (Decimal("100"), None, "none"))

    def test_single_open(self):
        self.s.open("Иванов", "123", "2026-10-21T08:00:00")
        with self.assertRaises(ValueError):
            self.s.open("Петров", "456", "2026-10-21T09:00:00")

    def test_survives_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "j.db"
            j = Journal(path)
            sh = ShiftJournal(j).open("Иванов", "123", "2026-10-21T08:00:00", "нет бумаги")
            j.close()
            j2 = Journal(path)
            cur = ShiftJournal(j2).current()
            self.assertEqual((cur.id, cur.number, cur.opened_by, cur.kassa_note),
                             (sh.id, 1, "Иванов", "нет бумаги"))
            j2.close()

    def test_counters_start_end(self):
        sh = self.s.open("И", "1", "2026-10-21T08:00:00")
        self.s.set_counters(sh.id, "start", [CounterReading(1, 1, "АИ-92", Decimal("100.5")),
                                             CounterReading(1, 2, "АИ-95", None)])
        self.s.set_counters(sh.id, "end", [CounterReading(1, 1, "АИ-92", Decimal("120.5")),
                                           CounterReading(1, 2, "АИ-95", Decimal("7")),
                                           CounterReading(2, 1, "ДТ", Decimal("3"))])
        rows = {(r["pump"], r["nozzle"]): r for r in self.s.counters(sh.id)}
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[(1, 1)]["start"], Decimal("100.5"))
        self.assertEqual(rows[(1, 1)]["end"], Decimal("120.5"))
        self.assertEqual((rows[(1, 1)]["start_source"], rows[(1, 1)]["end_source"]), ("trk", "trk"))
        self.assertIsNone(rows[(1, 2)]["start"])
        self.assertEqual(rows[(1, 2)]["start_source"], "none")
        self.assertIsNone(rows[(2, 1)]["start"])
        self.assertEqual(rows[(2, 1)]["end"], Decimal("3"))

    def test_cash_roundtrip(self):
        sh = self.s.open("И", "1", "2026-10-21T08:00:00")
        self.assertIsNone(self.s.cash(sh.id))
        self.s.save_cash(sh.id, CashMovement(extra=Decimal("1234.56"), to_bank=Decimal("10"),
                                             saved_at="2026-10-21T19:00:00"))
        self.s.save_cash(sh.id, CashMovement(extra=Decimal("1234.56"), cash_in=Decimal("5")))
        c = self.s.cash(sh.id)
        self.assertEqual((c.extra, c.cash_in, c.to_bank), (Decimal("1234.56"), Decimal("5"), Decimal("0")))

    def test_price_changes_and_report(self):
        rid = self.s.add_price_change("2026-10-21T09:00:00", "АИ-92", Decimal("50"), Decimal("51.5"), "И",
                                      {"ok": ["ТРК 1 пист. 1"], "failed": []})
        self.s.set_price_sent(rid, {"ok": [], "failed": ["ТРК 3: нет связи"]})
        p = self.s.price_changes()
        self.assertEqual((p[0]["new_price"], p[0]["sent"]["failed"]), (Decimal("51.5"), ["ТРК 3: нет связи"]))
        sh = self.s.open("И", "1", "2026-10-21T08:00:00")
        self.s.set_report(sh.id, "r.html")
        self.assertEqual(self.s.get(sh.id).report_path, "r.html")

    def test_fills_of_window(self):
        _fill(self.j, "2026-10-21T07:00:00")
        sh = self.s.open("И", "1", "2026-10-21T08:00:00")
        _fill(self.j, "2026-10-21T09:00:00")
        self.assertEqual(len(fills_of(self.j, sh, "2026-10-21T10:00:00")), 1)
        sh = self.s.close(sh.id, "И", "1", "2026-10-21T12:00:00", False, None)
        _fill(self.j, "2026-10-21T13:00:00")
        got = fills_of(self.j, sh, "2026-10-21T14:00:00")
        self.assertEqual([f["finished"] for f in got], ["2026-10-21T09:00:00"])


if __name__ == "__main__":
    unittest.main()
