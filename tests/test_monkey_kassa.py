"""«Обезьяна» с кассой: эмулятор ККТ в стенде, правило 10 «у налива с чековым основанием есть запись о чеке»,
действия «Чек» / «Без чека» / окно «Касса» / отказ кассы."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from azsfront.controller import Order  # noqa: E402
from azsfront.kassa.journal import ReceiptJournal  # noqa: E402
from azsfront.kassa.service import KassaService  # noqa: E402
from azsfront.protocols.common import FillResult, PresetKind  # noqa: E402
from azsfront.testing import rules  # noqa: E402
from azsfront.testing.actions import ALL_ACTIONS  # noqa: E402
from azsfront.testing.harness import Harness  # noqa: E402
from azsfront.testing.monkey import run_monkey  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
D = Decimal


class KassaHarness(unittest.TestCase):
    def make(self, seed=3):
        h = Harness("demo", seed)
        self.addCleanup(h.close)
        return h

    def row(self, h, payment="наличные"):
        nz = h.station.find(1, 1)
        order = Order(PresetKind.VOLUME, D("10"), D("61.50"), prepaid=D("615.00"), payment=payment)
        return nz, h.journal.add(nz, order, FillResult(D("10.00"), D("615.00"), D("61.50")))

    def test_demo_has_kassa(self):
        h = self.make()
        self.assertIsInstance(h.menu.kassa, KassaService)
        self.assertIsNotNone(h.ws.receipts)

    def test_receipt_rule_catches_missing_row(self):
        h = self.make()
        self.row(h)                                         # налив записан мимо окна — чека нет
        found = rules.check_receipts(h)
        self.assertEqual([f.rule for f in found], [10])

    def test_receipt_rule_clean_after_fill(self):
        h = self.make()
        nz, row = self.row(h)
        h.ws.events.emit("fill", (nz, row))
        h.wait_idle()
        self.assertEqual(rules.check_receipts(h), [])
        self.assertEqual(ReceiptJournal(h.journal).since("2000-01-01")[0]["fill_id"], row["id"])

    def test_tech_fill_needs_no_receipt(self):
        h = self.make()
        self.row(h, payment="технологический отпуск")
        self.assertEqual(rules.check_receipts(h), [])

    def test_duplicate_fd_is_finding(self):
        h = self.make()
        for _ in range(2):
            nz, row = self.row(h)
            h.ws.events.emit("fill", (nz, row))
            h.wait_idle()
        rj = ReceiptJournal(h.journal)
        rows = rj.since("2000-01-01")
        with h.journal.lock:
            h.journal.db.execute("UPDATE receipts SET fd = ? WHERE id = ?", (rows[0]["fd"], rows[1]["id"]))
            h.journal.db.commit()
        self.assertEqual([f.rule for f in rules.check_receipts(h)], [10])

    def test_busy_pumps_counts_receipt_choice(self):
        h = self.make()
        nz, row = self.row(h, payment="банковская карта")       # у карты в стенде — выбор ЧЕК / БЕЗ ЧЕКА
        h.ws.events.emit("fill", (nz, row))
        h.wait_idle()
        self.assertEqual(rules.busy_pumps(h.station, h.ws.receipts), [1])
        self.assertEqual(rules.busy_pumps(h.station), [])

    def test_close_stops_kassa(self):
        h = Harness("demo", 3)
        svc = h.menu.kassa
        h.close()
        self.assertIsNone(svc._thread)                      # поток кассы не переживает стенд

    def test_zero_fill_needs_no_receipt(self):
        h = self.make()
        nz = h.station.find(1, 1)
        order = Order(PresetKind.VOLUME, D("10"), D("61.50"), prepaid=D("615.00"), payment="наличные")
        h.journal.add(nz, order, FillResult(D("0.00"), D("0.00"), D("61.50")))
        self.assertEqual(rules.check_receipts(h), [])

    def test_kassa_actions_listed(self):
        names = {a.name for a in ALL_ACTIONS}
        for name in ("Чек", "Без чека", "касса: команда", "касса: строка чека", "касса: отказ"):
            self.assertIn(name, names)

    def test_rule_in_check_all(self):
        self.assertIn(rules.check_receipts, rules.ALL_RULES)


class KassaRun(unittest.TestCase):
    def test_short_run_with_kassa_no_findings(self):
        r = run_monkey("demo", seed=11, steps=200, out_dir=None)
        self.assertEqual([(f.rule, f.text) for f in r.findings], [])
        self.assertFalse(r.hung)


if __name__ == "__main__":
    unittest.main()
