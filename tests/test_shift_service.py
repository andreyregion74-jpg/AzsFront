"""Служба смены (shift/service.py)."""

import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.bases import shift_settings  # noqa: E402
from azsfront.controller import Journal  # noqa: E402
from azsfront.protocols.common import State  # noqa: E402
from azsfront.shift.model import CashMovement  # noqa: E402
from azsfront.shift.service import ShiftService  # noqa: E402
from tests.test_station import make  # noqa: E402


class Service(unittest.TestCase):
    def setUp(self):
        self.journal = Journal(":memory:")
        self.svc = ShiftService(self.journal, clock_now=lambda: datetime(2026, 10, 21, 8, 0, 0))

    def tearDown(self):
        self.journal.close()

    def test_open_reads_counters(self):
        st, _, _ = make()
        nz = st.find(1, 1)
        nz.status.state = State.OFFLINE        # пистолет без связи
        shift, no_data = self.svc.open(st, "Иванов И.И.", "740000000000", "note")
        self.assertTrue(self.svc.is_open)
        self.assertEqual(shift.number, 1)
        self.assertEqual(shift.opened_at, "2026-10-21T08:00:00")
        self.assertEqual(shift.kassa_note, "note")
        self.assertEqual(len(no_data), 1)
        self.assertIn(f"ТРК {nz.pump} пист. {nz.number}", no_data[0])
        rows = self.svc.sj.counters(shift.id)
        self.assertEqual(len(rows), len(st.nozzles))
        self.assertIsNone(next(r for r in rows if r["pump"] == nz.pump and r["nozzle"] == nz.number)["start"])
        self.assertEqual(self.svc.cashier(), ("Иванов И.И.", "740000000000"))

    def test_open_validates_inn(self):
        st, _, _ = make()
        with self.assertRaisesRegex(ValueError, "ИНН — 12 цифр"):
            self.svc.open(st, "Иванов", "123")
        with self.assertRaisesRegex(ValueError, "ИНН — 12 цифр"):
            self.svc.open(st, "Иванов", "12345678901a")
        with self.assertRaisesRegex(ValueError, "Укажите старшего смены"):
            self.svc.open(st, "  ", "")
        self.assertFalse(self.svc.is_open)
        self.svc.open(st, "Иванов", "")          # пустой ИНН допустим
        self.assertTrue(self.svc.is_open)

    def test_blockers(self):
        st, _, _ = make()
        cfg = shift_settings({})
        shift, _ = self.svc.open(st, "Иванов", "")
        self.assertEqual(self.svc.close_blockers(["ТРК 1", "ТРК 2"], 1, cfg), [
            "Закрыть смену нельзя — идут операции: ТРК 1, ТРК 2",
            "Есть ненапечатанные чеки — напечатайте или закройте без чека (Касса)",
            "Не введено движение наличных денег"])
        self.assertEqual(self.svc.close_blockers([], 0, cfg), ["Не введено движение наличных денег"])
        self.assertEqual(self.svc.close_blockers([], 0, {**cfg, "cash_required": False}), [])
        self.svc.sj.save_cash(shift.id, CashMovement(saved_at="2026-10-21T09:00:00"))
        self.assertEqual(self.svc.close_blockers([], 0, cfg), [])

    def test_close_with_and_without_z(self):
        st, _, _ = make()
        with self.assertRaisesRegex(ValueError, "Смена не открыта"):
            self.svc.close(False, None)
        with self.assertRaisesRegex(ValueError, "Смена не открыта"):
            self.svc.read_end(st)
        self.svc.open(st, "Иванов И.И.", "740000000000")
        no_data = self.svc.read_end(st)
        self.assertEqual(no_data, [])
        closed = self.svc.close(True, 7)
        self.assertFalse(self.svc.is_open)
        self.assertTrue(closed.z_done)
        self.assertEqual(closed.z_shift, 7)
        self.assertEqual((closed.closed_by, closed.closed_inn), ("Иванов И.И.", "740000000000"))
        self.assertEqual(closed.closed_at, "2026-10-21T08:00:00")
        self.assertIsNone(self.svc.cashier())
        self.svc.open(st, "Петров", "")
        closed = self.svc.close(False, None)
        self.assertFalse(closed.z_done)
        self.assertIsNone(closed.z_shift)
        self.assertEqual(closed.number, 2)

    def test_read_end_writes_end(self):
        st, _, _ = make()
        shift, _ = self.svc.open(st, "Иванов", "")
        self.svc.read_end(st)
        self.assertTrue(all(r["end"] is not None for r in self.svc.sj.counters(shift.id)))

    def test_demo(self):
        st, _, _ = make()
        self.svc.ensure_open_demo(st, "Демо", "")
        first = self.svc.current()
        self.assertIsNotNone(first)
        self.svc.ensure_open_demo(st, "Другой", "")
        self.assertEqual(self.svc.current().id, first.id)


if __name__ == "__main__":
    unittest.main()
