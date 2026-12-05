import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from azsfront.controller import Journal
from azsfront.levels.journal import BlockEvent, Measure, Receipt, TankJournal

T0 = datetime(2026, 10, 21, 8, 0, 0)


def _m(tank=1, minutes=0, vol="1000", **kw) -> Measure:
    return Measure(tank=tank, at=T0 + timedelta(minutes=minutes), user="Иванов", volume_l=Decimal(vol), **kw)


def _r(tank=1, minutes=10, acc="5000", **kw) -> Receipt:
    at = T0 + timedelta(minutes=minutes)
    return Receipt(tank=tank, started_at=at - timedelta(minutes=5), at=at, user="Иванов", accepted_l=Decimal(acc), **kw)


class TankJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "j.sqlite3"
        self.j = Journal(self.path)
        self.addCleanup(self.j.db.close)
        self.t = TankJournal(self.j)

    def test_measure_roundtrip_ml(self):
        i = self.t.add_measure(_m(vol="6400.5", level_mm=1234, water_mm=12, water_l=Decimal("3.25"),
                                  density=Decimal("745.5"), temperature=Decimal("11.5"),
                                  calc_l=Decimal("6390.0004"), diff_l=Decimal("10.4996"), base=False))
        raw = self.j.db.execute("SELECT volume_ml, water_ml, calc_ml, diff_ml FROM tank_events WHERE id = ?",
                                (i,)).fetchone()
        self.assertEqual(raw, (6400500, 3250, 6390000, 10500))     # HALF_UP до мл
        m = self.t.last_measure(1)
        self.assertEqual((m.id, m.volume_l, m.level_mm, m.water_mm), (i, Decimal("6400.5"), 1234, 12))
        self.assertEqual((m.water_l, m.density, m.temperature), (Decimal("3.25"), Decimal("745.5"), Decimal("11.5")))
        self.assertEqual((m.calc_l, m.diff_l, m.base, m.at), (Decimal("6390"), Decimal("10.5"), False, T0))

    def test_half_up_rounding(self):
        self.t.add_measure(_m(vol="0.0005"))
        self.assertEqual(self.t.last_measure(1).volume_l, Decimal("0.001"))

    def test_last_base_skips_non_base(self):
        a = self.t.add_measure(_m(minutes=0, vol="1000"))
        b = self.t.add_measure(_m(minutes=5, vol="900", base=False))
        self.assertEqual(self.t.last_base(1).id, a)
        self.assertEqual(self.t.last_measure(1).id, b)
        self.assertIsNone(self.t.last_base(2))
        self.assertIsNone(self.t.last_measure(2))

    def test_last_quality_from_receipt(self):
        self.assertEqual(self.t.last_quality(1), (None, None))
        self.t.add_measure(_m(minutes=0, density=Decimal("740"), temperature=Decimal("10")))
        self.assertEqual(self.t.last_quality(1), (Decimal("740"), Decimal("10")))
        self.t.add_receipt(_r(minutes=10, density=Decimal("750.2"), temperature=Decimal("12")))
        self.assertEqual(self.t.last_quality(1), (Decimal("750.2"), Decimal("12")))
        self.t.add_measure(_m(minutes=20))                        # без плотности — не перебивает
        self.assertEqual(self.t.last_quality(1), (Decimal("750.2"), Decimal("12")))
        self.assertEqual(self.t.last_quality(2), (None, None))

    def test_receipt_roundtrip(self):
        r = _r(doc_l=Decimal("5010"), doc_density=Decimal("751"), doc_temperature=Decimal("9.5"),
               doc_mass_kg=Decimal("3762.51"), before_id=4, sold_l=Decimal("12.345"))
        i = self.t.add_receipt(r)
        self.assertEqual(self.t.db.execute("SELECT doc_mass_g FROM tank_events WHERE id = ?", (i,)).fetchone()[0],
                         3762510)
        got = self.t.receipts_after(1, None)[0]
        self.assertEqual((got.id, got.accepted_l, got.doc_l, got.doc_density, got.doc_temperature),
                         (i, Decimal("5000"), Decimal("5010"), Decimal("751"), Decimal("9.5")))
        self.assertEqual((got.doc_mass_kg, got.before_id, got.after_id, got.sold_l, got.started_at),
                         (Decimal("3762.51"), 4, None, Decimal("12.345"), r.started_at))

    def test_receipts_after_excludes_with_after_measure_and_before_since(self):
        self.t.add_receipt(_r(minutes=10))                         # старый — до since
        done = self.t.add_receipt(_r(minutes=20, after_id=7))      # уже есть замер после
        open_ = self.t.add_receipt(_r(minutes=30))
        self.t.add_receipt(_r(tank=2, minutes=40))
        since = T0 + timedelta(minutes=10)                          # at > since: ровно since не берём
        self.assertEqual([r.id for r in self.t.receipts_after(1, since)], [open_])
        self.assertEqual(len(self.t.receipts_after(1, None)), 2)
        self.assertNotIn(done, [r.id for r in self.t.receipts_after(1, None)])

    def test_receipt_with_measures_one_transaction(self):
        b, a, r = _m(minutes=0, vol="2000"), _m(minutes=9, vol="6900"), _r(acc="5000")
        rid = self.t.add_receipt_with_measures(r, b, a)
        got = self.t.receipts_after(1, None)
        self.assertEqual(got, [])                                   # замер «после» есть
        ev = self.t.events(1)
        rec = next(e for e in ev if isinstance(e, Receipt))
        self.assertEqual((rec.id, rec.before_id, rec.after_id), (rid, b.id, a.id))
        self.assertEqual(len([e for e in ev if isinstance(e, Measure)]), 2)

    def test_receipt_with_measures_rolls_back(self):
        b = _m(minutes=0)
        r = _r()
        r.accepted_l = "bad"                                        # падает при записи приёма
        with self.assertRaises(Exception):
            self.t.add_receipt_with_measures(r, b, None)
        self.assertEqual(self.t.events(1), [])

    def test_block_unblock_persist(self):
        self.t.block(2, "Иванов", T0)
        self.t.block(2, "Петров", T0 + timedelta(minutes=1))       # повторный — без второй строки и события
        self.assertEqual(self.t.blocked(), {2})
        j2 = Journal(self.path)                                     # новая сессия на том же файле
        self.addCleanup(j2.db.close)
        self.assertEqual(TankJournal(j2).blocked(), {2})
        self.t.unblock(2, "Иванов", T0 + timedelta(minutes=2))
        self.assertEqual(self.t.blocked(), set())
        self.t.unblock(2, "Иванов")                                 # снятие незаблокированного — безвредно
        ev = [e for e in self.t.events(2) if isinstance(e, BlockEvent)]
        self.assertEqual([(e.blocked, e.user) for e in ev], [(False, "Иванов"), (True, "Иванов")])

    def test_events_order_desc(self):
        self.t.add_measure(_m(minutes=0))
        self.t.add_receipt(_r(minutes=10))
        self.t.block(1, "Иванов", T0 + timedelta(minutes=20))
        self.t.add_measure(_m(tank=2, minutes=30))
        ev = self.t.events(1)
        self.assertEqual([type(e) for e in ev], [BlockEvent, Receipt, Measure])
        self.assertEqual(len(self.t.events(1, limit=2)), 2)
        self.assertEqual([e.at for e in ev], sorted((e.at for e in ev), reverse=True))

    def test_base_before_and_between(self):
        self.t.add_measure(_m(minutes=0, vol="1000"))
        self.t.add_measure(_m(minutes=30, vol="2000", base=False))
        self.t.add_measure(_m(minutes=60, vol="3000"))
        self.t.add_measure(_m(tank=2, minutes=40, vol="9999"))
        self.assertIsNone(self.t.base_before(1, T0 - timedelta(minutes=1)))
        self.assertEqual(self.t.base_before(1, T0 + timedelta(minutes=45)).volume_l, Decimal(1000))   # не-базовый пропущен
        self.assertEqual(self.t.base_before(1, T0 + timedelta(minutes=60)).volume_l, Decimal(3000))   # at <= момента
        after = _m(minutes=95, vol="4000", base=False)
        self.t.add_receipt(_r(minutes=10, acc="500"))
        self.t.add_receipt_with_measures(_r(minutes=100, acc="700"), None, after)
        self.t.add_receipt(_r(minutes=120, acc="900"))
        self.t.add_receipt(_r(tank=2, minutes=20, acc="1"))
        at = lambda m: T0 + timedelta(minutes=m)
        got = lambda **kw: [r.accepted_l for r in self.t.receipts_between(1, **kw)]
        self.assertEqual(got(start=None, end=at(200)), [500, 700, 900])
        self.assertEqual(got(start=at(10), end=at(120)), [700, 900])          # (start, end]
        self.assertEqual(got(start=None, end=at(200), open_only=True), [500, 900])
        self.assertEqual(got(start=at(10), end=at(119)), [700])
        self.assertEqual([m.volume_l for m in self.t.measures_between(1, at(0), at(95))], [2000, 3000, 4000])
        self.assertEqual(self.t.measures_between(1, at(100), at(200)), [])

    def test_quality_before(self):
        self.assertEqual(self.t.quality_before(1, T0 + timedelta(minutes=100)), (None, None))
        self.t.add_measure(_m(minutes=10, density=Decimal("740"), temperature=Decimal("10")))
        self.t.add_receipt(_r(minutes=30, density=Decimal("745"), temperature=Decimal("12")))
        self.t.add_measure(_m(minutes=50))                           # без плотности — пропускается
        self.t.add_measure(_m(minutes=60, density=Decimal("750"), temperature=Decimal("14")))
        at = lambda m: T0 + timedelta(minutes=m)
        self.assertEqual(self.t.quality_before(1, at(5)), (None, None))
        self.assertEqual(self.t.quality_before(1, at(10)), (Decimal("740"), Decimal("10")))   # at ≤ момента
        self.assertEqual(self.t.quality_before(1, at(55)), (Decimal("745"), Decimal("12")))
        self.assertEqual(self.t.quality_before(1, at(60)), (Decimal("750"), Decimal("14")))
        self.assertEqual(self.t.quality_before(2, at(60)), (None, None))

    def test_measure_before(self):
        self.t.add_measure(_m(minutes=10, vol="100"))
        self.t.add_measure(_m(minutes=50, vol="200", base=False))
        at = lambda m: T0 + timedelta(minutes=m)
        self.assertIsNone(self.t.measure_before(1, at(5)))
        self.assertEqual(self.t.measure_before(1, at(40)).volume_l, 100)
        self.assertEqual(self.t.measure_before(1, at(50)).volume_l, 200)      # любой замер, не только базовый


if __name__ == "__main__":
    unittest.main()
