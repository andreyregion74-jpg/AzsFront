"""Станция и скидки: цена со скидкой уходит на колонку, пересчёт по факту налива, колонки журнала."""

import json
import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station, _pump_price, default_config  # noqa: E402
from azsfront.discounts.calc import quote  # noqa: E402
from azsfront.discounts.model import Discount, Step  # noqa: E402
from azsfront.protocols.common import FillResult, PresetKind, Rejected, State  # noqa: E402
from azsfront.ui.postmodel import underfill_refund  # noqa: E402

D = Decimal
D1 = Discount(1, "Зелёные 80 к", True, (Step("*", D("0"), "rub", D("0.80")),))
D2 = Discount(2, "От 20 л", True, (Step("*", D("20"), "rub", D("1.00")),))
D3 = Discount(3, "3 %", True, (Step("*", D("0"), "pct", D("3")),))
DFIX = Discount(4, "Фикс выше базы", True, (Step("*", D("0"), "fix", D("70.00")),))
BASE = D("61.50")                       # ТРК 1 пист. 1, АИ-92 в default_config

_journals: list = []


def _journal(path: str = ":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def make(start_mode="auto", tune=None):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": start_mode}
    if tune is not None:
        tune(cfg)
    st = Station(cfg, _journal(), clock=clock)
    events = []
    st.on_event = lambda kind, data: events.append((kind, data))
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock, events


def run(st, clock, seconds, step=0.5):
    t = 0.0
    while t < seconds:
        clock.advance(step)
        st.poll_once()
        t += step


def pricing(kind, value):
    return quote([D1, D2], "АИ-92", BASE, kind, D(value))


def fills(events):
    return [d[1] for k, d in events if k == "fill"]


def pour_to(st, clock, nz, liters):
    """Снять кран, налить ровно liters и повесить кран (налив прерван клиентом)."""
    emu = nz.line.emulator
    m = emu.nozzles[nz.addr]
    m.flow = D("1")                     # 1 л/с — время налива точно в литрах
    emu.lift(nz.addr)
    run(st, clock, 2)
    clock.advance(float(D(liters) - m.dispensed))
    emu.hang(nz.addr)
    run(st, clock, 2)
    if nz.order is not None and nz.awaiting:
        st.finish(nz)                   # недолив: оператор закрывает продажу


class StationDiscounts(unittest.TestCase):
    def test_volume_order_sends_discount_price(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        p = pricing(PresetKind.VOLUME, 25)
        order = st.preset(nz, PresetKind.VOLUME, D("25"), pricing=p)
        self.assertEqual(order.price, D("59.70"))
        self.assertIs(order.pricing, p)
        emu = nz.line.emulator
        self.assertEqual(emu.nozzles[nz.addr].price, D("59.70"))
        emu.lift(nz.addr)
        run(st, clock, 25)
        emu.hang(nz.addr)
        run(st, clock, 2)
        f = fills(events)[0]
        self.assertEqual(f["volume"], "25.00")
        self.assertEqual(f["price"], "59.70")
        self.assertEqual(f["amount"], "1492.50")
        self.assertEqual(f["base_price"], "61.50")
        self.assertEqual(f["discount"], "45.00")
        self.assertEqual(json.loads(f["discounts"]), [{"code": 1, "name": "Зелёные 80 к", "sum": "20.00"},
                                                      {"code": 2, "name": "От 20 л", "sum": "25.00"}])
        row = st.journal.recent(1)[0]
        self.assertEqual((row["base_price"], row["discount"]), ("61.50", "45.00"))

    def test_full_tank_by_fact(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        emu = nz.line.emulator
        emu.nozzles[nz.addr].tank_left = D("25")
        p = pricing(PresetKind.FULL, 0)
        st.preset(nz, PresetKind.FULL, D(0), pricing=p)
        self.assertEqual(emu.nozzles[nz.addr].price, D("60.70"))
        emu.lift(nz.addr)
        run(st, clock, 25)
        emu.hang(nz.addr)
        run(st, clock, 2)
        f = fills(events)[0]
        self.assertEqual(D(f["volume"]), D("25"))
        self.assertEqual(f["price"], "59.70")
        self.assertEqual(f["amount"], "1492.50")
        self.assertEqual(f["discount"], "45.00")

    def test_cash_full_tank_refund_grows(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        p = pricing(PresetKind.FULL, 0)
        st.preset(nz, PresetKind.MONEY, D("2000"), prepaid=D("2000"), pricing=p)
        pour_to(st, clock, nz, 25)
        f = fills(events)[0]
        self.assertEqual(D(f["volume"]), D("25"))
        self.assertEqual(f["amount"], "1492.50")
        self.assertEqual(f["refund"], "507.50")

    def test_underfill_keeps_price(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, D("25"), pricing=pricing(PresetKind.VOLUME, 25))
        pour_to(st, clock, nz, 18)
        f = fills(events)[0]
        self.assertEqual(D(f["volume"]), D("18"))
        self.assertEqual(f["price"], "59.70")
        self.assertEqual(f["amount"], "1074.60")

    def test_price_changed_rejected(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        p = pricing(PresetKind.VOLUME, 25)
        nz.price = D("62.00")
        log = list(nz.line.emulator.nozzles[nz.addr].log)
        with self.assertRaises(Rejected) as cm:
            st.preset(nz, PresetKind.VOLUME, D("25"), pricing=p)
        self.assertIn("цена изменилась — оформите заказ заново", str(cm.exception))
        self.assertIsNone(nz.order)
        self.assertEqual(nz.line.emulator.nozzles[nz.addr].log, log)

    def test_held_order_allow_uses_order_price(self):
        st, clock, events = make("confirm")
        nz = st.find(1, 1)
        order = st.preset(nz, PresetKind.VOLUME, D("25"), pricing=pricing(PresetKind.VOLUME, 25))
        self.assertTrue(order.held)
        self.assertEqual(order.price, D("59.70"))
        st.allow(nz)
        self.assertEqual(nz.line.emulator.nozzles[nz.addr].price, D("59.70"))

    def test_no_pricing_unchanged(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        order = st.preset(nz, PresetKind.VOLUME, D("10"))
        self.assertIsNone(order.pricing)
        self.assertEqual(order.price, BASE)
        emu = nz.line.emulator
        emu.lift(nz.addr)
        run(st, clock, 10)
        emu.hang(nz.addr)
        run(st, clock, 2)
        f = fills(events)[0]
        self.assertEqual((f["price"], f["amount"]), ("61.50", "615.00"))
        self.assertEqual((f["base_price"], f["discount"], f["discounts"]), ("", "", ""))

    def test_old_journal_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            db = sqlite3.connect(path)
            db.execute("""CREATE TABLE fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, finished TEXT, pump INTEGER, nozzle INTEGER,
                addr INTEGER, line TEXT, fuel TEXT, preset_kind TEXT, preset_value TEXT, price TEXT, volume TEXT,
                amount TEXT, prepaid TEXT, refund TEXT, payment TEXT, overfill INTEGER, transaction_no TEXT,
                counter_start TEXT, counter_end TEXT, counter_check TEXT, accepted TEXT)""")
            db.commit()
            db.close()
            j = Journal(path)
            try:
                cols = {r[1] for r in j.db.execute("PRAGMA table_info(fills)")}
                self.assertTrue({"base_price", "discount", "discounts"} <= cols)
                st, clock, events = make()
                nz = st.find(1, 1)
                from azsfront.protocols.common import FillResult
                row = j.add(nz, None, FillResult(D("5"), D("307.50"), BASE))
                self.assertEqual(row["discount"], "")
                self.assertEqual(len(j.recent()), 1)
            finally:
                j.close()

    def test_by_fact_error_keeps_fill(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        emu = nz.line.emulator
        emu.nozzles[nz.addr].tank_left = D("25")
        p = pricing(PresetKind.FULL, 0)

        def broken(*a):
            raise RuntimeError("сбой расчёта")
        object.__setattr__(p, "by_fact", broken)
        st.preset(nz, PresetKind.FULL, D(0), pricing=p)
        emu.lift(nz.addr)
        run(st, clock, 25)
        emu.hang(nz.addr)
        run(st, clock, 2)
        f = fills(events)[0]
        self.assertEqual(D(f["volume"]), D("25"))
        self.assertEqual(f["price"], "60.70")               # по данным колонки, без пересчёта
        self.assertEqual(f["amount"], "1517.50")
        self.assertEqual(f["base_price"], "61.50")
        self.assertEqual(f["discount"], "20.00")
        self.assertIsNone(nz.order)
        self.assertIn(nz.status.state, (State.IDLE, State.CALLING))

    def pour_and_hang(self, st, clock, nz, liters):
        emu = nz.line.emulator
        m = emu.nozzles[nz.addr]
        m.flow = D("1")
        emu.lift(nz.addr)
        run(st, clock, 2)
        clock.advance(float(D(liters) - m.dispensed))
        emu.hang(nz.addr)
        run(st, clock, 2)

    def test_underfill_panel_refund_by_fact(self):
        """Пост «вернуть» — по факту налива со скидкой, как журнал: 2000 − 25 × 59,70 = 507,50 (не 482,50)."""
        from datetime import datetime
        from azsfront.messages import MessageBoard, check_station
        st, clock, events = make()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, D("2000"), prepaid=D("2000"), pricing=pricing(PresetKind.FULL, 0))
        self.pour_and_hang(st, clock, nz, 25)
        self.assertTrue(nz.awaiting)
        self.assertEqual(D(nz.status.volume), D("25"))
        self.assertEqual(underfill_refund(nz), D("507.50"))
        board = MessageBoard()
        check_station(board, st, datetime.now(), 0.0, 30)
        text = next(m.text for m in board.active(0.0) if m.key == "underfill:1")
        self.assertIn("507,50", text)
        st.finish(nz)
        self.assertEqual(fills(events)[0]["refund"], "507.50")

    def test_underfill_panel_refund_by_fact_error_falls_back(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        p = pricing(PresetKind.FULL, 0)
        st.preset(nz, PresetKind.MONEY, D("2000"), prepaid=D("2000"), pricing=p)

        def broken(*a):
            raise RuntimeError("сбой")
        object.__setattr__(p, "by_fact", broken)
        nz.status.volume, nz.status.amount = D("25"), D("1517.50")
        self.assertEqual(underfill_refund(nz), D("482.50"))           # сумма колонки

    def test_one_decimal_line_price_rounded_up(self):
        """Линия с 1 знаком цены: 61,50 − 3 % = 59,66 уходит на колонку как 59,7 (вверх) — и в заказ, и в журнал."""
        def one_dec(cfg):
            cfg["lines"][0]["currency_decimals"] = 1
        st, clock, events = make(tune=one_dec)
        nz = st.find(1, 1)
        p = quote([D3], "АИ-92", BASE, PresetKind.VOLUME, D(10))
        self.assertEqual(p.price, D("59.66"))
        order = st.preset(nz, PresetKind.VOLUME, D("10"), pricing=p)
        emu = nz.line.emulator
        self.assertEqual(order.price, D("59.7"))
        self.assertEqual(emu.nozzles[nz.addr].price, order.price)
        emu.lift(nz.addr)
        run(st, clock, 10)
        emu.hang(nz.addr)
        run(st, clock, 2)
        f = fills(events)[0]
        self.assertEqual(D(f["price"]), D("59.7"))
        self.assertEqual(D(f["amount"]), D("597"))
        self.assertEqual(f["discount"], "18.00")
        self.assertEqual(json.loads(f["discounts"]), [{"code": 3, "name": "3 %", "sum": "18.00"}])

    def test_pump_price_helper(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        drv = nz.line.driver
        p = quote([D3], "АИ-92", BASE, PresetKind.VOLUME, D(10))     # 59,66
        self.assertEqual(_pump_price(nz, p), D("59.66"))             # 2 знака — как есть
        drv.cur = 1
        self.assertEqual(_pump_price(nz, p), D("59.7"))
        drv.cur = 0
        self.assertEqual(_pump_price(nz, p), D("60"))
        tiny = quote([Discount(5, "1 к", True, (Step("*", D("0"), "rub", D("0.01")),))], "АИ-92", BASE,
                     PresetKind.VOLUME, D(10))
        self.assertEqual(_pump_price(nz, tiny), BASE)                 # 61,49 → 62 выше базы: базовая
        nz.line.driver = object()                                     # шаг цены неизвестен
        self.assertEqual(_pump_price(nz, p), D("59.66"))

    def test_fix_above_base_no_zero_rows(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        p = quote([DFIX], "АИ-92", BASE, PresetKind.FULL, D(0))
        self.assertEqual((p.price, p.applied), (BASE, ()))
        nz.line.emulator.nozzles[nz.addr].tank_left = D("10")
        st.preset(nz, PresetKind.FULL, D(0), pricing=p)
        emu = nz.line.emulator
        emu.lift(nz.addr)
        run(st, clock, 10)
        emu.hang(nz.addr)
        run(st, clock, 2)
        f = fills(events)[0]
        self.assertEqual((f["base_price"], f["discount"], f["discounts"]), ("", "", ""))
        p = quote([D1, DFIX], "АИ-92", BASE, PresetKind.FULL, D(0))
        self.assertEqual([a.code for a in p.applied], [1])

    def test_zero_volume_close_writes_no_discount(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        order = st.preset(nz, PresetKind.VOLUME, D("25"), pricing=pricing(PresetKind.VOLUME, 25))
        row = st.journal.add(nz, order, FillResult(D(0), D(0), order.price), check="не подтверждено")
        self.assertEqual((row["base_price"], row["discount"], row["discounts"]), ("", "", ""))

    def test_journal_discount_error_keeps_row(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        p = pricing(PresetKind.VOLUME, 25)

        def broken(volume, amount):
            raise RuntimeError("сбой разбивки")
        object.__setattr__(p, "split", broken)
        order = st.preset(nz, PresetKind.VOLUME, D("25"), pricing=p)
        row = st.journal.add(nz, order, FillResult(D("25"), D("1492.50"), D("59.70")))
        self.assertEqual((row["base_price"], row["discount"], row["discounts"]), ("", "", ""))
        self.assertEqual(row["amount"], "1492.50")
        self.assertEqual(len(st.journal.recent()), 1)

    def test_iskra_reset_volume_by_fact(self):
        """Искра после «Сброса»: итоги по суммарнику, затем пересчёт по факту (порог 20 л взят)."""
        st, clock, events = make()
        nz = st.find(3, 1)                                      # АИ-95 69,50, Искра
        p = quote([D1, D2], "АИ-95", D("69.50"), PresetKind.FULL, D(0))
        order = st.preset(nz, PresetKind.MONEY, D("2000"), prepaid=D("2000"), pricing=p)
        self.assertEqual(order.price, D("68.70"))
        st.poll_once()
        nz.order.reset_volume = D("25.00")
        st.cancel(nz)
        self.assertIsNone(nz.order)
        f = fills(events)[0]
        self.assertEqual((f["volume"], f["price"], f["amount"]), ("25.00", "67.70", "1692.50"))
        self.assertEqual((f["discount"], f["refund"]), ("45.00", "307.50"))

    def test_azt_pending_fill_by_fact(self):
        """АЗТ, режим confirm_first: итоги ждут оператора в pending_fill; «Отменить заказ» — пересчёт по факту."""
        def confirm_first(cfg):
            cfg["lines"][0]["topup_mode"] = "confirm_first"
        st, clock, events = make(tune=confirm_first)
        nz = st.find(1, 2)                                      # АИ-95 69,50
        nz.line.emulator.topup_after_confirm = True
        p = quote([D1, D2], "АИ-95", D("69.50"), PresetKind.FULL, D(0))
        st.preset(nz, PresetKind.MONEY, D("2000"), prepaid=D("2000"), pricing=p)
        self.pour_and_hang(st, clock, nz, 25)
        self.assertIsNotNone(nz.pending_fill)
        self.assertEqual(nz.pending_fill.volume, D("25"))
        st.cancel(nz)
        f = fills(events)[0]
        self.assertEqual((D(f["volume"]), f["price"], f["amount"]), (D("25"), "67.70", "1692.50"))
        self.assertEqual((f["discount"], f["refund"]), ("45.00", "307.50"))


if __name__ == "__main__":
    unittest.main()
