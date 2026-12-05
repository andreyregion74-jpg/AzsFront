"""Суммарники ТРК и сверка «счётчик ↔ программа» (shift/counters.py)."""

import contextlib
import io
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.protocols.common import PresetKind, ProtocolError, State, Totals  # noqa: E402
from azsfront.shift.counters import NO_DATA, CounterRow, pump_totals, read_counters, reconcile  # noqa: E402
from tests.test_station import make, run  # noqa: E402


def cnt(pump=1, nozzle=1, start="100", end="110", fuel="АИ-92"):
    return {"pump": pump, "nozzle": nozzle, "fuel": fuel,
            "start": None if start is None else D(start), "end": None if end is None else D(end),
            "start_source": "trk", "end_source": "trk"}


def fill(volume, pump=1, nozzle=1, payment="наличные"):
    return {"pump": str(pump), "nozzle": str(nozzle), "volume": str(volume), "payment": payment}


class Reading(unittest.TestCase):
    def test_read_from_emulator(self):
        st, clock, _ = make()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, D("2"))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 5)
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 2)
        got = {(r.pump, r.nozzle): r for r in read_counters(st)}
        self.assertEqual(len(got), len(st.nozzles))
        r = got[(1, 1)]
        self.assertEqual(r.fuel, nz.fuel)
        self.assertEqual(r.value, nz.line.emulator.nozzles[nz.addr].total_l)

    def test_offline_and_invalid(self):
        st, _, _ = make()
        off, bad, boom = st.find(1, 1), st.find(2, 1), st.find(3, 1)
        off.status.state = State.OFFLINE
        off.line.driver.totals = lambda addr: self.fail("OFFLINE не опрашивается")
        bad.line.driver.totals = lambda addr: Totals(D("5"), valid=False)

        def raising(addr):
            raise ProtocolError("нет ответа")
        boom.line.driver.totals = raising
        got = {(r.pump, r.nozzle): r.value for r in read_counters(st)}
        self.assertIsNone(got[(1, 1)])
        self.assertIsNone(got[(2, 1)])
        self.assertIsNone(got[(3, 1)])

    def test_driver_crash_value_none(self):
        """Сбой драйвера (ValueError — кривой адрес PDE, испорченный ответ) не срывает чтение: value=None, ошибка
        — в журнал событий станции."""
        st, _, events = make()
        boom = st.find(1, 1)
        orig = boom.line.driver.totals

        def crash(addr):
            if addr == boom.addr:
                raise ValueError("invalid literal for int()")
            return orig(addr)
        boom.line.driver.totals = crash
        with contextlib.redirect_stderr(io.StringIO()) as err:
            got = {(r.pump, r.nozzle): r.value for r in read_counters(st)}
        self.assertIsNone(got[(1, 1)])
        self.assertIsNotNone(got[(2, 1)])
        self.assertIn("ValueError", err.getvalue())
        self.assertTrue(any(k == "error" and "суммарники" in str(d[1]) for k, d in events))


class Reconcile(unittest.TestCase):
    def one(self, c, fills, tol="0.1"):
        (row,) = reconcile([c], fills, D(tol))
        return row

    def test_norm_and_tolerance_edge(self):
        row = self.one(cnt(end="110.1"), [fill("10")])
        self.assertEqual((row.verdict, row.bad, row.diff), ("в норме", False, D("0.1")))
        row = self.one(cnt(end="110.11"), [fill("10")])
        self.assertEqual(row.verdict, "перелив по ТРК 1: 0,11 л")
        self.assertTrue(row.bad)
        self.assertEqual((row.by_counter, row.by_program), (D("10.11"), D("10")))

    def test_underfill(self):
        row = self.one(cnt(end="109"), [fill("10")])
        self.assertEqual(row.verdict, "недолив по ТРК 1: 1,00 л")
        self.assertTrue(row.bad)

    def test_tech_counts(self):
        row = self.one(cnt(end="115"), [fill("10"), fill("5", payment="технологический отпуск"),
                                        fill("3", pump=2), fill("3", nozzle=2)])
        self.assertEqual(row.by_program, D("15"))
        self.assertEqual(row.verdict, "в норме")

    def test_counter_went_down(self):
        row = self.one(cnt(start="100", end="90"), [fill("10")])
        self.assertEqual(row.verdict, "счётчик ТРК уменьшился — проверьте колонку")
        self.assertTrue(row.bad)

    def test_new_nozzle_no_start(self):
        row = self.one(cnt(start=None), [fill("10")])
        self.assertEqual(row.verdict, NO_DATA.format(pump=1, nozzle=1))
        self.assertTrue(row.bad)
        self.assertIsNone(row.diff)
        self.assertEqual(row.by_program, D("10"))

    def test_open_shift(self):
        rows = reconcile([cnt(end=None), cnt(nozzle=2, end=None)], [fill("4")], D("0.1"))
        self.assertTrue(all(r.verdict == "" and not r.bad for r in rows))
        self.assertEqual(rows[0].by_program, D("4"))

    def test_closed_shift_all_no_end(self):
        """Закрытая смена, у которой на конец не считался ни один счётчик, — «не передала данные», а не открытая."""
        rows = reconcile([cnt(end=None), cnt(nozzle=2, end=None)], [fill("4")], D("0.1"), is_open=False)
        self.assertEqual([r.verdict for r in rows], [NO_DATA.format(pump=1, nozzle=1), NO_DATA.format(pump=1, nozzle=2)])
        self.assertTrue(all(r.bad for r in rows))

    def test_open_shift_explicit(self):
        rows = reconcile([cnt(end="110")], [fill("10")], D("0.1"), is_open=True)
        self.assertEqual((rows[0].verdict, rows[0].bad, rows[0].diff), ("", False, None))

    def test_empty_volume(self):
        f = fill("10")
        f["volume"] = None
        row = self.one(cnt(end="100"), [f])
        self.assertEqual((row.by_program, row.verdict), (D(0), "в норме"))

    def test_pump_totals(self):
        rows = reconcile([cnt(end="111"), cnt(nozzle=2, end="102"), cnt(pump=2, end="110"),
                          cnt(pump=2, nozzle=2, end=None, start=None)], [fill("10")], D("0.1"))
        self.assertIsInstance(rows[0], CounterRow)
        t = pump_totals(rows)
        self.assertEqual(t[1], D("3"))        # (11-10) + (2-0)
        self.assertIsNone(t[2])


if __name__ == "__main__":
    unittest.main()
