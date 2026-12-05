"""Сквозные сценарии продажи на имитаторе (оба протокола)."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Order, Station, default_config  # noqa: E402
from azsfront.protocols.common import NozzleStatus, PresetKind, Rejected, State  # noqa: E402

_journals: list = []                    # закрываются после модуля — без ResourceWarning в выводе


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


def make():
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": "auto"}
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


class Sale(unittest.TestCase):
    def fills(self, events):
        return [d[1] for k, d in events if k == "fill"]

    def scenario_volume(self, pump):
        st, clock, events = make()
        nz = st.find(pump, 1)
        emu = nz.line.emulator
        self.assertEqual(nz.status.state, State.IDLE)
        st.preset(nz, PresetKind.VOLUME, Decimal("20"))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        emu.lift(nz.addr)
        run(st, clock, 3)
        self.assertEqual(nz.status.state, State.FUELING)
        self.assertGreater(nz.status.volume, 0)
        run(st, clock, 20)                                   # 1,5 л/с -> 20 л за ~13,4 с
        emu.hang(nz.addr)
        run(st, clock, 2)
        fills = self.fills(events)
        self.assertEqual(len(fills), 1, nz.status)
        f = fills[0]
        self.assertEqual(Decimal(f["volume"]), Decimal("20"))
        self.assertEqual(Decimal(f["amount"]), Decimal("1230.00"))       # 20 × 61,50
        self.assertIsNone(nz.order)
        self.assertIn(nz.status.state, (State.IDLE, State.CALLING))
        return st

    def test_volume_topaz(self):
        self.scenario_volume(1)

    def test_volume_iskra(self):
        st, clock, events = make()
        nz = st.find(3, 1)                                   # Искра, АИ-95 69,50
        emu = nz.line.emulator
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        emu.lift(nz.addr)
        run(st, clock, 10)
        self.assertEqual(nz.line.driver.mode, "remaining")   # режим «остаток дозы» определился сам
        emu.hang(nz.addr)
        run(st, clock, 1)
        f = self.fills(events)[0]
        self.assertEqual((Decimal(f["volume"]), Decimal(f["amount"])), (Decimal("10.000"), Decimal("695.00")))

    def test_money_dose_not_multiple_of_price_is_full(self):
        """100 ₽ при 61,50 — доза 1,62 л = 99,63 ₽: копейки от округления дозы до литров — не недолив.

        Денежный заказ пересчитывается в литры (1000 ₽ / 170 → «T 00588») и после отпуска всей дозы
        закрывает продажу как полную. Кран висит снятым — закрытие по окончании дозы, без «Закрыть».
        """
        for pump in (1, 3):
            st, clock, events = make()
            nz = st.find(pump, 1)
            st.preset(nz, PresetKind.MONEY, Decimal("100"))
            nz.line.emulator.lift(nz.addr)
            run(st, clock, 5)
            self.assertFalse(nz.awaiting, f"ТРК {pump}")
            self.assertEqual([k for k, _ in events].count("underfill"), 0, f"ТРК {pump}")
            f = self.fills(events)
            self.assertEqual(len(f), 1, f"ТРК {pump}: {nz.status}")
            self.assertLess(Decimal(f[0]["amount"]), Decimal("100"))
            self.assertEqual(f[0]["underfilled"], "", f"ТРК {pump}: станция сочла дозу полной")
            self.assertIsNone(nz.order)

    def test_money_underfill_one_step_short(self):
        """Не долито хоть 0,01 л (Искра — 0,001 л) от денежной дозы — недолив."""
        st, _, _ = make()
        for pump, full, short in ((1, "1.62", "1.61"), (3, "1.438", "1.437")):       # 100 ₽: 61,50 / 69,50
            nz = st.find(pump, 1)
            nz.order = Order(PresetKind.MONEY, Decimal("100"), nz.price, Decimal("100"))
            self.assertFalse(st.underfilled(nz, NozzleStatus(State.FINISHED, volume=Decimal(full))), pump)
            self.assertTrue(st.underfilled(nz, NozzleStatus(State.FINISHED, volume=Decimal(short))), pump)

    def test_money_underfill_refund(self):
        """Предоплата 2000 ₽, клиент повесил кран раньше — недолив, возврат сдачи."""
        for pump in (1, 3):
            st, clock, events = make()
            nz = st.find(pump, 1)
            emu = nz.line.emulator
            st.preset(nz, PresetKind.MONEY, Decimal("2000"))
            emu.lift(nz.addr)
            run(st, clock, 8, step=1.0)                       # ~12 л
            emu.hang(nz.addr)
            run(st, clock, 3)
            # недолив сам не закрывается — ждём решения оператора
            self.assertEqual(self.fills(events), [], f"ТРК {pump}")
            self.assertTrue(nz.awaiting)
            self.assertEqual([k for k, _ in events].count("underfill"), 1)
            st.finish(nz)                                     # оператор: «Закрыть»
            f = self.fills(events)[0]
            self.assertFalse(nz.awaiting)
            self.assertGreater(Decimal(f["volume"]), 0)
            self.assertEqual(Decimal(f["prepaid"]), Decimal("2000.00"))
            self.assertEqual(Decimal(f["refund"]), Decimal("2000.00") - Decimal(f["amount"]))
            self.assertGreater(Decimal(f["refund"]), 0, f"ТРК {pump}")
            self.assertEqual(f["underfilled"], "1", f"ТРК {pump}")

    def test_full_tank(self):
        for pump in (1, 3):
            st, clock, events = make()
            nz = st.find(pump, 1)
            emu = nz.line.emulator
            st.preset(nz, PresetKind.FULL, Decimal(0))
            emu.lift(nz.addr)
            run(st, clock, 40)                                # бак клиента 37,4 л
            emu.hang(nz.addr)
            run(st, clock, 1)
            f = self.fills(events)[0]
            self.assertEqual(Decimal(f["volume"]), Decimal("37.40"), f"ТРК {pump}")

    def test_stop_and_resume_iskra(self):
        st, clock, events = make()
        nz = st.find(3, 2)
        emu = nz.line.emulator
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        emu.lift(nz.addr)
        run(st, clock, 3)
        st.stop_fuel(nz)
        st.poll_once()
        self.assertEqual(nz.status.state, State.STOPPED)          # кран снят — заказ не закрыт
        part = nz.status.volume
        st.resume(nz)                                              # долив
        run(st, clock, 10)
        emu.hang(nz.addr)
        run(st, clock, 1)
        f = self.fills(events)[0]
        self.assertGreater(part, 0)
        self.assertEqual(Decimal(f["volume"]), Decimal("10.000"))

    def test_cancel_before_fuel(self):
        for pump in (1, 3):
            st, clock, events = make()
            nz = st.find(pump, 2)
            st.preset(nz, PresetKind.VOLUME, Decimal("5"))
            st.cancel(nz)
            st.poll_once()
            self.assertIsNone(nz.order)
            self.assertEqual(nz.status.state, State.IDLE, f"ТРК {pump}")
            self.assertEqual(self.fills(events), [])

    def test_busy_and_validation(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        with self.assertRaises(Rejected):
            st.preset(nz, PresetKind.VOLUME, Decimal("5"))       # второй заказ на тот же пистолет
        with self.assertRaises(Rejected):
            st.preset(st.find(1, 2), PresetKind.VOLUME, Decimal("0"))

    def test_price_and_totals(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        st.set_price(nz, Decimal("62.10"))
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 10)
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 1)
        self.assertEqual(Decimal(self.fills(events)[0]["amount"]), Decimal("621.00"))
        t = st.totals(nz)
        self.assertEqual(t.volume, Decimal("125053.27"))           # 125043,27 + 10
        t3 = st.totals(st.find(3, 1))
        self.assertTrue(t3.valid)
        self.assertEqual(t3.volume, Decimal("125043.27"))

    def test_lift_before_payment_direct_start(self):
        """Клиент снял кран до оплаты: 'V' после санкционирования, налив без перевеса крана."""
        st, clock, events = make()
        nz = st.find(1, 1)
        emu = nz.line.emulator
        emu.lift(nz.addr)
        st.poll_once()
        self.assertEqual(nz.status.state, State.CALLING)
        st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        self.assertEqual(emu.nozzles[nz.addr].log[-4:], ["Q", "T", "2", "V"])     # как на стенде
        run(st, clock, 2)
        self.assertEqual(nz.status.state, State.FUELING)

    def test_topaz_underfill_then_topup(self):
        """АЗТ 2.0: кран повесили раньше дозы -> «НЕДОЛИВ», оператор делает «Долив» -> доза доливается."""
        st, clock, events = make()
        nz = st.find(1, 2)
        emu = nz.line.emulator
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        emu.lift(nz.addr)
        run(st, clock, 3)
        emu.hang(nz.addr)
        run(st, clock, 2)
        self.assertTrue(nz.awaiting)
        self.assertEqual(nz.status.state, State.FINISHED)
        st.resume(nz)                                      # U + 2
        self.assertFalse(nz.awaiting)
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        emu.lift(nz.addr)
        run(st, clock, 10)
        emu.hang(nz.addr)
        run(st, clock, 2)
        f = self.fills(events)[0]
        self.assertEqual(Decimal(f["volume"]), Decimal("10"))   # долитая доза закрылась сама

    def confirm_first_setup(self):
        cfg = default_config()
        cfg["workstation"] = {"start_mode": "auto"}
        cfg["lines"][0]["topup_mode"] = "confirm_first"
        clock = Clock()
        st = Station(cfg, _journal(), clock=clock)
        events = []
        st.on_event = lambda kind, data: events.append((kind, data))
        for line in st.lines:
            line.open()
        st.poll_once()
        nz = st.find(1, 2)
        emu = nz.line.emulator
        emu.topup_after_confirm = True
        st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        emu.lift(nz.addr)
        run(st, clock, 3)
        emu.hang(nz.addr)
        run(st, clock, 2)
        return st, clock, events, nz, emu

    def test_topaz_confirm_first_topup_confirms_first(self):
        """Режим confirm_first: «8» уходит сразу при недоливе, «Долив» = «U» + «2», продажа одна на полную дозу."""
        st, clock, events, nz, emu = self.confirm_first_setup()
        log = emu.nozzles[nz.addr].log
        self.assertTrue(nz.awaiting)
        self.assertIsNotNone(nz.pending_fill)
        self.assertLess(nz.pending_fill.volume, Decimal("10"))
        self.assertEqual(self.fills(events), [])                 # продажа ещё не закрыта
        self.assertIn("8", log)                                  # налив подтверждён до решения оператора
        st.resume(nz)
        self.assertEqual(log[-2:], ["U", "2"])
        self.assertFalse(nz.awaiting)
        self.assertIsNone(nz.pending_fill)
        emu.lift(nz.addr)
        run(st, clock, 10)
        emu.hang(nz.addr)
        run(st, clock, 2)
        fills = self.fills(events)
        self.assertEqual(len(fills), 1)
        self.assertEqual(Decimal(fills[0]["volume"]), Decimal("10"))

    def test_topaz_confirm_first_cancel_after_confirm_uses_saved_totals(self):
        """«Отменить заказ» после «8»: итоги из сохранённых, колонке команд не шлём, налитое — в журнал."""
        st, clock, events, nz, emu = self.confirm_first_setup()
        poured = nz.pending_fill.volume
        log = emu.nozzles[nz.addr].log
        n_before = len(log)
        st.cancel(nz)
        self.assertEqual(log[n_before:].count("8"), 0)
        self.assertFalse(nz.awaiting)
        self.assertIsNone(nz.order)
        fills = self.fills(events)
        self.assertEqual(len(fills), 1)
        self.assertEqual(Decimal(fills[0]["volume"]), poured)

    def test_topaz_confirm_first_underfill_refund_from_saved_totals(self):
        """После «8» колонка показывает 0 л — «вернуть» на плашке и в сообщении считается по сохранённым итогам."""
        from azsfront.ui.postmodel import underfill_calc
        st, clock, events, nz, emu = self.confirm_first_setup()
        pf = nz.pending_fill
        self.assertGreater(pf.volume, 0)
        self.assertEqual(nz.status.volume, 0)                    # колонка после «8» уже сброшена
        short_l, refund = underfill_calc(nz)
        self.assertEqual(short_l, Decimal("10") - pf.volume)
        self.assertEqual(refund, (Decimal("10") * nz.order.price).quantize(Decimal("0.01")) - pf.amount)

    def test_close_modes_by_payment(self):
        """Вид оплаты с «Печать чека в конце налива» + «Отмена печати» у вида оплаты -> полная доза тоже ждёт оператора."""
        for pump in (1, 3):
            cfg = default_config()
            cfg["workstation"] = {"start_mode": "auto"}
            cfg["payments"] = {"наличные": {"close_confirm": "always"}, "банковская карта": {"close_confirm": "never"}}
            clock = Clock()
            st = Station(cfg, _journal(), clock=clock)
            events = []
            st.on_event = lambda k, d: events.append((k, d))
            for line in st.lines:
                line.open()
            st.poll_once()
            cash, card = st.find(pump, 1), st.find(pump, 2)
            # один заказ на пост: сначала карта (закрывается сама), потом наличные (ждут оператора)
            st.preset(card, PresetKind.VOLUME, Decimal("2"), payment="банковская карта")
            card.line.emulator.lift(card.addr)
            run(st, clock, 4)
            card.line.emulator.hang(card.addr)
            run(st, clock, 2)
            self.assertEqual([f["nozzle"] for f in self.fills(events)], [2], f"ТРК {pump}: карта закрылась сама")
            self.assertIsNone(card.order)
            st.preset(cash, PresetKind.VOLUME, Decimal("5"), payment="наличные")
            cash.line.emulator.lift(cash.addr)
            run(st, clock, 8)
            cash.line.emulator.hang(cash.addr)
            run(st, clock, 2)
            self.assertEqual(len(self.fills(events)), 1, f"ТРК {pump}: наличные ждут оператора")
            self.assertTrue(cash.awaiting)
            self.assertIn("await_close", [k for k, _ in events])
            st.finish(cash)
            self.assertEqual(Decimal(self.fills(events)[1]["volume"]), Decimal("5"))

    def test_cashless_never_still_waits_on_underfill(self):
        """Безнал с режимом «never»: полная доза закрывается сама, недолив ждёт оператора («Чек, возврат N ₽»)."""
        st = Station(default_config(), _journal())
        card = Order(PresetKind.VOLUME, Decimal("2"), Decimal("61.50"), payment="банковская карта")
        st.payments["банковская карта"]["kind"] = "cashless"
        self.assertEqual(st.close_mode(card), "underfill")
        st.payments["банковская карта"]["kind"] = "cash"
        self.assertEqual(st.close_mode(card), "never")

    def test_price_over_100(self):
        """Цена 170 ₽: в формате 2.2 не помещается — отказ с подсказкой (иначе ушло бы 70,00);
        в формате 3.1 (currency_decimals = 1) — уходит «1700» и налив считается верно."""
        st, clock, events = make()
        nz = st.find(1, 1)
        nz.price = Decimal("170.00")
        with self.assertRaises(Rejected) as cm:
            st.preset(nz, PresetKind.MONEY, Decimal("1000"))
        self.assertIn("3.1", str(cm.exception))
        self.assertIsNone(nz.order)

        cfg = default_config()
        cfg["workstation"] = {"start_mode": "auto"}
        cfg["lines"][0]["currency_decimals"] = 1
        clock = Clock()
        st = Station(cfg, _journal(), clock=clock)
        fills = []
        st.on_event = lambda k, d: fills.append(d[1]) if k == "fill" else None
        for line in st.lines:
            line.open()
        st.poll_once()
        nz = st.find(1, 1)
        nz.price = Decimal("170.0")
        st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        emu = nz.line.emulator
        self.assertEqual(emu.nozzles[nz.addr].price, Decimal("170.0"))
        emu.lift(nz.addr)
        run(st, clock, 6)
        emu.hang(nz.addr)
        run(st, clock, 2)
        self.assertEqual((Decimal(fills[0]["volume"]), Decimal(fills[0]["amount"])), (Decimal("5"), Decimal("850.0")))

    def test_counters_checked(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal("7"))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 10)
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 1)
        f = self.fills(events)[0]
        self.assertEqual(Decimal(f["counter_end"]) - Decimal(f["counter_start"]), Decimal("7"))
        self.assertEqual(f["counter_check"], "ok")

    def test_offline(self):
        st, clock, events = make()
        nz = st.find(1, 1)
        nz.line.emulator.nozzles.pop(nz.addr)                      # рукав «пропал» с линии
        st.poll_once()
        self.assertEqual(nz.status.state, State.OFFLINE)

    def test_bmu(self):
        st, clock, events = make()
        nz = st.find(2, 1)
        nz.line.emulator.bmu_preset(nz.addr, Decimal("5"))
        st.poll_once()
        self.assertEqual(nz.status.state, State.BMU_PRESET)
        st.authorize_bmu(nz)
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)


if __name__ == "__main__":
    unittest.main()
