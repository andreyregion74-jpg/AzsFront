"""Модель строки поста: что показывать оператору (без Qt)."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.bases import load_bases  # noqa: E402
from azsfront.controller import Journal, Order, Station, default_config  # noqa: E402
from azsfront.protocols.common import NozzleStatus, PresetKind, ProtocolError, Rejected, State  # noqa: E402
from azsfront.ui.postmodel import HELD_TEXT, PostColor, fmt_liters, fmt_money, post_view  # noqa: E402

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


BASES = load_bases(default_config())


def make(mode="confirm"):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": mode}
    st = Station(cfg, _journal(), clock=clock)
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock


def run(st, clock, seconds, step=0.5):
    t = 0.0
    while t < seconds:
        clock.advance(step)
        st.poll_once()
        t += step


def view(st, pump):
    nozzles = [n for n in st.nozzles if n.pump == pump]
    return post_view(pump, nozzles, pump in st.blocked, pump in st.disabled, BASES)


class PostModel(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(fmt_money(Decimal("3433.6")), "3 433,60")
        self.assertEqual(fmt_liters(Decimal("42.92")), "42,92")
        self.assertEqual(fmt_money(None), "")
        self.assertEqual(fmt_liters(Decimal("37.125")), "37,13")
        self.assertEqual(fmt_money(Decimal("0.125")), "0,13")
        self.assertEqual(fmt_money(Decimal(0)), "0,00")
        self.assertEqual(fmt_money(Decimal("1234567.89")), "1 234 567,89")

    def test_cash_icon_by_short_not_default(self):
        st, _ = make("confirm")
        cfg = default_config()
        for name, p in cfg["payments"].items():
            p["default"] = name == "банковская карта"
        bases = load_bases(cfg)
        nz = st.find(1, 1)
        nzs = [n for n in st.nozzles if n.pump == 1]
        st.preset(nz, PresetKind.MONEY, Decimal(500), payment="наличные")
        self.assertEqual(post_view(1, nzs, False, False, bases).icon, "cash")
        st.cancel(nz)
        st.preset(nz, PresetKind.MONEY, Decimal(500), payment="банковская карта")
        self.assertEqual(post_view(1, nzs, False, False, bases).icon, "card")
        self.assertEqual(fmt_liters(None), "")

    def test_idle_lists_fuels(self):
        st, _ = make()
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.IDLE)
        self.assertEqual(v.fuel, "АИ-92/АИ-95")
        self.assertFalse(v.fuel_bold)
        self.assertEqual((v.order, v.liters, v.amount, v.icon, v.problem), ("", "", "", "", ""))

    def test_nozzle_up(self):
        st, clock = make()
        nz = st.find(1, 2)
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 1)
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.NOZZLE_UP)
        self.assertEqual(v.fuel, nz.fuel)
        self.assertTrue(v.fuel_bold)
        self.assertEqual(v.problem, f"▲ СНЯТ ПИСТОЛЕТ {nz.fuel}")

    def test_held_order_is_dose_set(self):
        st, _ = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        v = view(st, 1)
        # заказ только в программе: цвет «Свободен», заказ и подсказка видны; «Готов к пуску» — после «Пуска»
        self.assertEqual(v.color, PostColor.IDLE)
        self.assertEqual(v.problem, HELD_TEXT)
        self.assertEqual(v.order, "500 ₽")
        self.assertEqual(v.fuel, nz.fuel)
        self.assertTrue(v.fuel_bold)
        self.assertEqual(v.icon, "cash")

    def test_ready_only_after_start(self):
        st, clock = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertEqual(view(st, 1).color, PostColor.IDLE)
        st.allow(nz)                                            # «Пуск»: доза ушла на колонку и принята
        run(st, clock, 1)
        v = view(st, 1)
        self.assertEqual((v.color, v.problem), (PostColor.DOSE_SET, "▼ СНИМИТЕ ПИСТОЛЕТ"))

    def test_order_and_order_nozzle_up_is_dose_up(self):
        st, clock = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 1)
        v = view(st, 1)
        self.assertEqual((v.color, v.problem), (PostColor.NOZZLE_UP, HELD_TEXT))   # до «Пуска» — «Пистолет снят»
        st.allow(nz)
        run(st, clock, 1)
        v = view(st, 1)
        if v.color != PostColor.FUELING:                        # колонка ещё ждёт — «Готов к пуску»
            self.assertEqual(v.color, PostColor.DOSE_UP)
            self.assertEqual(v.problem, "▲ ПИСТОЛЕТ СНЯТ")
        self.assertEqual(v.order, "500 ₽")                      # заказ не сокращается — надпись в широкой колонке
        self.assertEqual(v.fuel, nz.fuel)
        self.assertTrue(v.fuel_bold)

    def test_order_and_other_nozzle_same_fuel(self):
        st, clock = make("confirm")
        nz, other = st.find(1, 1), st.find(1, 2)
        other.fuel = nz.fuel
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        other.line.emulator.lift(other.addr)
        run(st, clock, 1)
        v = view(st, 1)
        self.assertEqual((v.color, v.order, v.problem), (PostColor.NOZZLE_UP, "500 ₽", HELD_TEXT))

    def test_order_and_other_fuel_lifted_is_wrong_fuel(self):
        st, clock = make("confirm")
        nz, other = st.find(1, 1), st.find(1, 2)            # АИ-92 / АИ-95
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        other.line.emulator.lift(other.addr)
        run(st, clock, 1)
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.WRONG_FUEL)
        self.assertEqual(v.order, "500 ₽")
        self.assertEqual(v.problem, f"⚠ снят {other.fuel}, заказ {nz.fuel}")   # коротко: полное — в сообщении
        self.assertEqual(v.fuel, nz.fuel)                       # топливо заказа, а не снятого крана

    def test_order_without_lift_still_dose_set(self):
        st, clock = make("confirm")
        st.preset(st.find(1, 1), PresetKind.MONEY, Decimal(500))
        run(st, clock, 1)
        v = view(st, 1)
        self.assertEqual((v.color, v.order, v.problem), (PostColor.IDLE, "500 ₽", HELD_TEXT))

    def test_lifted_colors(self):
        from azsfront.ui import theme
        for table in (theme.POST_COLORS, theme.THEMES["dark"]["post"]):
            # спецификация: заказ задан (пистолет снят или нет) — «Готов к пуску»; не тот пистолет — «Авария»
            self.assertEqual(table[PostColor.DOSE_UP], table[PostColor.DOSE_SET])
            self.assertNotEqual(table[PostColor.DOSE_UP][0], table[PostColor.NOZZLE_UP][0])
            self.assertEqual(table[PostColor.WRONG_FUEL], table[PostColor.FAULT])

    def test_order_cells_and_card_icon(self):
        st, _ = make("confirm")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(1000), payment="банковская карта")
        v = view(st, 1)
        self.assertEqual((v.order, v.icon), ("1 000 ₽", "card"))
        st.cancel(nz)
        st.preset(nz, PresetKind.VOLUME, Decimal(40))
        self.assertEqual(view(st, 1).order, "40 л")
        st.cancel(nz)
        st.preset(nz, PresetKind.FULL, Decimal(0))
        self.assertEqual(view(st, 1).order, "полный")

    def test_fueling_live_values(self):
        st, clock = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.FUELING)
        self.assertTrue(v.live)
        self.assertNotEqual(v.liters, "")
        self.assertTrue(v.amount.startswith("= "))

    def test_underfill_problem_text(self):
        st, _ = make("confirm")
        nz = st.find(1, 1)
        nz.order = Order(PresetKind.VOLUME, Decimal(40), Decimal("70"), payment="наличные")
        nz.status = NozzleStatus(State.FINISHED, nozzle_up=False, volume=Decimal("37.12"),
                                 amount=Decimal("2598.40"), price=Decimal("70"))
        nz.awaiting = True
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.UNDERFILL)
        self.assertEqual(v.problem, "вернуть клиенту 201,60 ₽ · недолив 2,88 л")
        self.assertEqual(v.icon, "alert")

    def test_offline(self):
        st, clock = make()
        nz = st.find(1, 1)

        def dead(addr):
            raise ProtocolError("нет ответа")
        nz.line.driver.poll = dead
        st.poll_once()
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.OFFLINE)
        self.assertEqual(v.problem, "нет связи")
        self.assertEqual(v.icon, "plug-x")

    def test_one_nozzle_offline_post_not_black(self):
        st, clock = make()
        st.find(1, 1).status = NozzleStatus(State.OFFLINE, error="нет ответа")
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.IDLE)               # пист. 2 отвечает — обычное состояние
        self.assertEqual(v.problem, "пист. 1: нет связи")
        self.assertEqual(v.icon, "plug-x")
        self.assertEqual(v.fuel, "АИ-92/АИ-95")
        nz2 = st.find(1, 2)
        orig = nz2.line.driver.poll

        def half(addr):                                         # отвечает только пист. 2 ТРК 1
            if addr != nz2.addr:
                raise ProtocolError("нет ответа")
            return orig(addr)
        nz2.line.driver.poll = half
        nz2.line.emulator.lift(nz2.addr)
        run(st, clock, 1)
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.NOZZLE_UP)          # снятый пистолет на отвечающем рукаве виден
        self.assertEqual(v.problem, f"▲ СНЯТ ПИСТОЛЕТ {nz2.fuel} · пист. 1: нет связи")

    def test_all_nozzles_offline_is_black(self):
        st, _ = make()
        for n in (1, 2):
            st.find(1, n).status = NozzleStatus(State.OFFLINE)
        v = view(st, 1)
        self.assertEqual((v.color, v.problem, v.icon), (PostColor.OFFLINE, "нет связи", "plug-x"))

    def test_order_on_offline_nozzle_stays_visible(self):
        st, _ = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))           # заказ отправлен в колонку
        nz.status = NozzleStatus(State.OFFLINE)
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.OFFLINE)            # не прячется за «ожиданием» пист. 2
        self.assertEqual(v.order, "30 л")
        self.assertEqual(v.fuel, nz.fuel)
        self.assertEqual(v.problem, "пист. 1: нет связи")

    def test_order_on_live_nozzle_with_other_offline(self):
        st, _ = make("confirm")
        st.preset(st.find(1, 2), PresetKind.MONEY, Decimal(500))
        st.find(1, 1).status = NozzleStatus(State.OFFLINE)
        v = view(st, 1)
        self.assertEqual((v.color, v.order, v.icon), (PostColor.IDLE, "500 ₽", "cash"))
        self.assertEqual(v.problem, HELD_TEXT + " · пист. 1: нет связи")

    def test_preset_on_offline_nozzle_rejected(self):
        st, _ = make("confirm")
        nz = st.find(1, 1)
        nz.status = NozzleStatus(State.OFFLINE)
        with self.assertRaises(Rejected) as e:
            st.preset(nz, PresetKind.VOLUME, Decimal(10))
        self.assertIn("нет связи", str(e.exception))
        self.assertIsNone(nz.order)
        st.preset(st.find(1, 2), PresetKind.VOLUME, Decimal(10))   # отвечающий рукав той же ТРК — можно

    def test_fault(self):
        st, _ = make()
        nz = st.find(1, 1)
        nz.status = NozzleStatus(State.ERROR, error="ошибка датчика")
        self.assertEqual(view(st, 1).color, PostColor.FAULT)

    def test_blocked_wins_over_fueling(self):
        st, clock = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        nz.status = NozzleStatus(State.FUELING, nozzle_up=True, volume=Decimal(5))
        v = post_view(1, [n for n in st.nozzles if n.pump == 1], True, False, BASES)
        self.assertEqual(v.color, PostColor.BLOCKED)
        self.assertEqual(v.icon, "lock")
        self.assertFalse(v.live)

    def test_disabled(self):
        st, _ = make()
        st.disable(1)
        v = view(st, 1)
        self.assertEqual(v.color, PostColor.DISABLED)
        v2 = post_view(1, [n for n in st.nozzles if n.pump == 1], True, True, BASES)
        self.assertEqual(v2.color, PostColor.DISABLED)

    def test_no_percent_anywhere(self):
        st, clock = make("auto")
        bases = BASES
        views = []

        def snap():
            for p in st.pumps():
                ns = [n for n in st.nozzles if n.pump == p]
                for b, d in ((False, False), (True, False), (False, True)):
                    views.append(post_view(p, ns, b, d, bases))
        snap()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        snap()
        nz.line.emulator.lift(nz.addr)
        for _ in range(8):
            run(st, clock, 1)
            snap()
        nz.awaiting = True
        snap()
        for v in views:
            for val in (v.order, v.fuel, v.liters, v.amount, v.icon, v.problem):
                self.assertNotIn("%", val)


if __name__ == "__main__":
    unittest.main()
