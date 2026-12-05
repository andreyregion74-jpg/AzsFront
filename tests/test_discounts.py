"""Скидки на топливо: модель (чтение конфига) и расчёт (ступени, сложение, каскад, по факту)."""

from __future__ import annotations

import unittest
from decimal import Decimal as D

from azsfront.discounts.calc import price_at, quote, step_for
from azsfront.discounts.model import Discount, Step, basis_discounts, load_discounts, parse_discount
from azsfront.protocols.common import PresetKind


def disc(code, name, *steps, enabled=True):
    return Discount(code, name, enabled, tuple(Step(f, D(s), k, D(v)) for f, s, k, v in steps))


D1 = disc(1, "Зелёные 80 к", ("*", "0", "rub", "0.80"))
D2 = disc(2, "От 20 л", ("*", "20", "rub", "1.00"))
D3 = disc(3, "1 %", ("*", "0", "pct", "1"))
BASE = D("56.00")


def raw(code=1, **kw):
    d = {"code": code, "name": "x", "enabled": True,
         "steps": [{"fuel": "*", "from": "0", "kind": "rub", "value": "0,80"}]}
    d.update(kw)
    return d


class ModelTests(unittest.TestCase):
    def test_load_reads_strings_with_comma(self):
        ds = load_discounts({"discounts": [raw()]})
        self.assertEqual(ds[1].steps, (Step("*", D("0"), "rub", D("0.80")),))

    def test_broken_skipped(self):
        bad = raw(2)
        bad["steps"][0]["value"] = "abc"
        nocode = raw()
        del nocode["code"]
        ds = load_discounts({"discounts": [raw(1), bad, nocode]})
        self.assertEqual(list(ds), [1])

    def test_parse_errors(self):
        for step in ({"kind": "x"}, {"value": "0"}, {"kind": "pct", "value": "101"}, {"from": "-1"}):
            d = raw()
            d["steps"][0].update(step)
            with self.assertRaises(ValueError, msg=str(step)):
                parse_discount(d)

    def test_basis_order_enabled_tech(self):
        cfg = {"discounts": [raw(1), raw(2)], "payments": {"карта": {"discounts": [2, 9, 1]}}}
        self.assertEqual([d.code for d in basis_discounts(cfg, "карта")], [2, 1])
        cfg["discounts"][0]["enabled"] = False
        self.assertEqual([d.code for d in basis_discounts(cfg, "карта")], [2])
        cfg["payments"]["тех"] = {"tech": True, "discounts": [1]}
        self.assertEqual(basis_discounts(cfg, "тех"), [])

    def test_broken_shapes_do_not_raise(self):
        for cfg in ({"discounts": 5}, {"discounts": "x"}, {"discounts": {"1": raw()}}, {"discounts": [5, None]}):
            self.assertEqual(load_discounts(cfg), {}, msg=str(cfg))
        self.assertEqual(load_discounts({"discounts": [raw(1, steps=5), raw(2)]}).keys(), {2})
        with self.assertRaises(ValueError) as cm:
            parse_discount(raw(steps=5))
        self.assertIn("Ступени скидки заданы неверно", str(cm.exception))
        with self.assertRaises(ValueError):
            parse_discount(raw(steps={"fuel": "*"}))
        self.assertEqual(parse_discount(raw(steps=None)).steps, ())
        ds = [raw(1)]
        for basis in (1, "1", {"1": 1}, [[1]], [None, "1", 1.0, True]):
            cfg = {"discounts": ds, "payments": {"карта": {"discounts": basis}}}
            self.assertEqual(basis_discounts(cfg, "карта"), [], msg=str(basis))
        for payments in ({"карта": 5}, {"карта": [1]}, {"карта": "x"}, 5, [1]):
            self.assertEqual(basis_discounts({"discounts": ds, "payments": payments}, "карта"), [],
                             msg=str(payments))
        cfg = {"discounts": [raw(1), raw(2)], "payments": {"карта": {"discounts": [[1], 2, "1", 1]}}}
        self.assertEqual([d.code for d in basis_discounts(cfg, "карта")], [2, 1])

    def test_basis_duplicate_code_applied_once(self):
        cfg = {"discounts": [raw(1), raw(2)], "payments": {"карта": {"discounts": [1, 2, 1, 1]}}}
        self.assertEqual([d.code for d in basis_discounts(cfg, "карта")], [1, 2])
        price, _ = price_at(basis_discounts(cfg, "карта"), "АИ-92", BASE, D(10))
        self.assertEqual(price, D("54.40"))


class CalcTests(unittest.TestCase):
    def test_sum_rub(self):
        p, _ = price_at([D1, D2], "АИ-92", BASE, D(0))
        self.assertEqual(p, D("55.20"))
        p, a = price_at([D1, D2], "АИ-92", BASE, D(25))
        self.assertEqual(p, D("54.20"))
        self.assertEqual([(x.code, x.per_liter) for x in a], [(1, D("0.80")), (2, D("1.00"))])

    def test_exact_fuel_beats_all(self):
        d = disc(1, "x", ("АИ-92", "0", "rub", "2.00"), ("*", "0", "rub", "0.50"))
        self.assertEqual(price_at([d], "АИ-92", BASE, D(0))[0], D("54.00"))
        self.assertEqual(price_at([d], "ДТ", D("70.00"), D(0))[0], D("69.50"))

    def test_largest_threshold(self):
        d = disc(1, "x", ("*", "0", "rub", "1"), ("*", "20", "rub", "2"))
        self.assertEqual(price_at([d], "АИ-92", BASE, D(25))[0], D("54.00"))
        self.assertEqual(step_for(d, "АИ-92", D(5)).value, D(1))
        self.assertIsNone(step_for(disc(1, "x", ("*", "20", "rub", "2")), "АИ-92", D(5)))

    def test_pct_rounds_up(self):
        d = disc(1, "x", ("*", "0", "pct", "3"))
        self.assertEqual(price_at([d], "АИ-92", D("56.10"), D(0))[0], D("54.42"))
        self.assertEqual(price_at([d], "АИ-92", BASE, D(0))[0], D("54.32"))

    def test_fix_min(self):
        fx = disc(4, "фикс", ("*", "0", "fix", "54.00"))
        p, a = price_at([D1, fx], "АИ-92", BASE, D(0))
        self.assertEqual(p, D("54.00"))
        self.assertEqual([x.per_liter for x in a], [D("0.80"), D("1.20")])
        p, a = price_at([D1, disc(4, "ф", ("*", "0", "fix", "60.00"))], "АИ-92", BASE, D(0))
        self.assertEqual(p, D("55.20"))
        self.assertEqual(sum(x.per_liter for x in a), D("0.80"))

    def test_floor_one_kopeck(self):
        d = disc(1, "x", ("*", "0", "rub", "100"))
        p, a = price_at([d], "АИ-92", BASE, D(0))
        self.assertEqual(p, D("0.01"))
        self.assertEqual(a[0].per_liter, D("55.99"))

    def test_cascade_money(self):
        self.assertEqual(quote([D1, D2], "АИ-92", BASE, PresetKind.MONEY, D(1000)).price, D("55.20"))
        self.assertEqual(quote([D1, D2], "АИ-92", BASE, PresetKind.MONEY, D(1150)).price, D("54.20"))

    def test_volume_and_full(self):
        self.assertEqual(quote([D1, D2], "АИ-92", BASE, PresetKind.VOLUME, D(25)).price, D("54.20"))
        self.assertEqual(quote([D1, D2], "АИ-92", BASE, PresetKind.FULL, D(0)).price, D("55.20"))

    def test_by_fact(self):
        full = quote([D1, D2], "АИ-92", BASE, PresetKind.FULL, D(0))
        price, amount, pr = full.by_fact(D(25), D("1380.00"))
        self.assertEqual((price, amount), (D("54.20"), D("1355.00")))
        self.assertEqual(pr.price, D("54.20"))
        price, amount, _ = full.by_fact(D(10), D("552.00"))
        self.assertEqual((price, amount), (D("55.20"), D("552.00")))
        vol = quote([D1, D2], "АИ-92", BASE, PresetKind.VOLUME, D(25))
        price, amount, _ = vol.by_fact(D(18), D("975.60"))
        self.assertEqual((price, amount), (D("54.20"), D("975.60")))

    def test_total_and_split(self):
        pr = quote([D1, D2], "АИ-92", BASE, PresetKind.VOLUME, D(25))
        self.assertEqual(pr.total(D(25), D("1355.00")), D("45.00"))
        self.assertEqual([(a.code, s) for a, s in pr.split(D(25), D("1355.00"))],
                         [(1, D("20.00")), (2, D("25.00"))])
        pr = quote([D1, D3], "АИ-92", BASE, PresetKind.VOLUME, D(18))
        self.assertEqual(pr.price, D("54.64"))
        self.assertEqual(pr.total(D("18.17"), D("992.81")), D("24.71"))
        self.assertEqual([(a.code, s) for a, s in pr.split(D("18.17"), D("992.81"))],
                         [(1, D("14.54")), (3, D("10.17"))])
        self.assertEqual(pr.names(), "Зелёные 80 к, 1 %")

    def test_by_fact_keeps_pump_price(self):
        full = quote([D1, D2], "АИ-92", BASE, PresetKind.FULL, D(0))       # 55,20
        price, amount, pr = full.by_fact(D(10), D("552.00"), D("55.2"))
        self.assertEqual((price, amount), (D("55.2"), D("552.00")))
        self.assertIs(pr, full)
        price, amount, _ = full.by_fact(D(25), D("1380.00"), D("55.2"))  # порог по факту — цена расчёта
        self.assertEqual((price, amount), (D("54.20"), D("1355.00")))

    def test_zero_contributions_dropped(self):
        fix_high = disc(4, "Фикс", ("*", "0", "fix", "60.00"))           # выше базовой 56,00
        price, applied = price_at([D1, fix_high], "АИ-92", BASE, D(10))
        self.assertEqual((price, [a.code for a in applied]), (D("55.20"), [1]))
        price, applied = price_at([fix_high], "АИ-92", BASE, D(10))
        self.assertEqual((price, applied), (BASE, ()))
        pr = quote([D1, fix_high], "АИ-92", BASE, PresetKind.VOLUME, D(10))
        self.assertEqual([a.code for a, _ in pr.split(D(10), D("552.00"))], [1])
        self.assertEqual(pr.split(D("0.01"), D("0.56")), [])             # 0,56 − 0,56 = 0: нулевой суммы нет

    def test_rounding_remainder_to_last_contributor(self):
        base = D("10.00")
        p1 = disc(1, "a", ("*", "0", "pct", "0.14"))
        p2 = disc(2, "b", ("*", "0", "pct", "0.14"))
        p3 = disc(3, "c", ("*", "0", "pct", "0.14"))
        fix_high = disc(4, "Фикс", ("*", "0", "fix", "9.99"))             # сработала, но не победила
        price, applied = price_at([p1, p2, p3, fix_high], "АИ-92", base, D(10))
        self.assertEqual(price, D("9.96"))
        self.assertEqual([(a.code, a.per_liter) for a in applied],
                         [(1, D("0.01")), (2, D("0.01")), (3, D("0.02"))])
        self.assertEqual(sum(a.per_liter for a in applied), base - price)

    def test_none_when_no_steps(self):
        self.assertIsNone(quote([], "АИ-92", BASE, PresetKind.FULL, D(0)))
        only_dt = disc(1, "ДТ", ("ДТ", "0", "rub", "1"))
        self.assertIsNone(quote([only_dt], "АИ-92", BASE, PresetKind.FULL, D(0)))

    def test_full_with_only_threshold(self):
        pr = quote([D2], "АИ-92", BASE, PresetKind.FULL, D(0))
        self.assertEqual((pr.price, pr.applied), (D("56.00"), ()))
        price, amount, _ = pr.by_fact(D(25), D("1400.00"))
        self.assertEqual((price, amount), (D("55.00"), D("1375.00")))


class OnStepTests(unittest.TestCase):
    def test_on_step(self):
        pct = Discount(3, "3 %", True, (Step("*", D("0"), "pct", D("3")),))
        p = quote([pct], "АИ-92", D("56.10"), PresetKind.VOLUME, D("10"))
        self.assertEqual(p.price, D("54.42"))
        self.assertEqual(p.on_step(1).price, D("54.5"))
        self.assertEqual(p.on_step(0).price, D("55"))
        self.assertEqual(p.on_step(None), p)
        self.assertEqual(p.on_step(True), p)
        tiny = Discount(4, "1 к", True, (Step("*", D("0"), "rub", D("0.01")),))
        self.assertEqual(quote([tiny], "АИ-92", D("56.1"), PresetKind.VOLUME, D("10")).on_step(0).price, D("56.1"))


if __name__ == "__main__":
    unittest.main()
