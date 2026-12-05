import time
import unittest
from unittest import mock
from datetime import datetime
from decimal import Decimal

from azsfront.controller import Journal, default_config
from azsfront.levels.journal import Measure, Receipt, TankJournal
from azsfront.tanks import (TankView, has_stock, load_tanks, sold_between, stock_at, tank_chip_text, tank_for,
                            tank_tip, tank_views)

TECH = "технологический отпуск"


def cfg(tanks, nozzles=None):
    nozzles = nozzles or [{"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "61.50"},
                          {"addr": 2, "pump": 1, "number": 2, "fuel": "АИ-95", "price": "69.50"}]
    return {"tanks": tanks, "lines": [{"name": "л", "nozzles": nozzles}]}


def t92(**kw):
    return {"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": 6500, **kw}


def put(j, finished, volume, pump=1, nozzle=1, fuel="АИ-92", payment="наличные"):
    j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment) "
                 "VALUES (?,?,?,?,?,?,?,?)", (finished, finished, pump, nozzle, fuel, volume, "0", payment))
    j.db.commit()


class TanksTests(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)

    def views(self, config, fill_limit=95):
        return tank_views(config, self.j, {TECH}, fill_limit)

    def test_no_tanks(self):
        self.assertEqual(load_tanks({}), [])
        self.assertEqual(self.views({}), [])

    def test_remaining_minus_journal(self):
        put(self.j, "2026-10-15T10:00:00", "10.00")
        put(self.j, "2026-10-15T10:05:00", "5.50")
        put(self.j, "2026-10-15T10:06:00", "99", nozzle=2, fuel="АИ-95")   # другое топливо
        v = self.views(cfg([t92()]))[0]
        self.assertEqual(v.remaining, Decimal("6484.5"))

    def test_tech_not_subtracted(self):
        put(self.j, "2026-10-15T10:00:00", "10.00", payment=TECH)
        put(self.j, "2026-10-15T10:05:00", "5.50")
        self.assertEqual(self.views(cfg([t92()]))[0].remaining, Decimal("6494.5"))

    def test_since_filters_old_fills(self):
        put(self.j, "2026-10-14T10:00:00", "100")
        put(self.j, "2026-10-15T10:05:00", "5")
        v = self.views(cfg([t92(since="2026-10-15T08:00:00")]))[0]
        self.assertEqual(v.remaining, Decimal("6495"))

    def test_to_receive_95_percent(self):
        v = self.views(cfg([t92(volume=6230)]))[0]
        self.assertEqual(v.to_receive, Decimal("3270"))
        v = self.views(cfg([t92(volume=9900)]))[0]
        self.assertEqual(v.to_receive, Decimal("0"))

    def test_low_flag(self):
        self.assertTrue(self.views(cfg([t92(volume=1105)]))[0].low)
        self.assertFalse(self.views(cfg([t92(volume=1500)]))[0].low)
        self.assertTrue(self.views(cfg([t92(volume=3000, low=3500)]))[0].low)

    def test_ambiguous_fuel_skipped(self):
        put(self.j, "2026-10-15T10:00:00", "10")
        tanks = [t92(), t92(number=2, volume=4000)]
        vs = self.views(cfg(tanks))
        self.assertEqual([v.remaining for v in vs], [Decimal("6500"), Decimal("4000")])
        self.assertIsNone(tank_for(1, 1, "АИ-92", cfg(tanks), load_tanks(cfg(tanks))))

    def test_explicit_tank_on_nozzle(self):
        put(self.j, "2026-10-15T10:00:00", "10")
        tanks = [t92(), t92(number=2, volume=4000)]
        nz = [{"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "61.50", "tank": 2}]
        c = cfg(tanks, nz)
        self.assertEqual(tank_for(1, 1, "АИ-92", c, load_tanks(c)).number, 2)
        vs = self.views(c)
        self.assertEqual([v.remaining for v in vs], [Decimal("6500"), Decimal("3990")])

    def test_unknown_nozzle_no_tank_and_empty_tank(self):
        put(self.j, "2026-10-15T10:00:00", "10", pump=9, nozzle=9, fuel="ДТ")
        self.assertEqual(self.views(cfg([t92()]))[0].remaining, Decimal("6500"))

    def test_unknown_stock_tank_ignored(self):
        """Резервуар, созданный переводом старого файла (остаток неизвестен): ни плашки."""
        put(self.j, "2026-10-15T10:00:00", "10", pump=1, nozzle=2, fuel="АИ-95")
        unknown = {"number": 2, "fuel": "АИ-95", "capacity": 10000, "volume": None}
        nz = [{"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92", "price": "61.50", "tank": 1},
              {"addr": 2, "pump": 1, "number": 2, "fuel": "АИ-95", "price": "69.50", "tank": 2}]
        c = cfg([t92(), unknown], nz)
        self.assertEqual([t.number for t in load_tanks(c)], [1])
        vs = self.views(c)
        self.assertEqual([(v.number, v.remaining) for v in vs], [(1, Decimal("6500"))])
        self.assertTrue(has_stock(c))
        only_unknown = cfg([unknown], nz[1:])
        self.assertEqual(self.views(only_unknown), [])
        self.assertFalse(has_stock(only_unknown))           # полоса резервуаров скрыта
        self.assertFalse(has_stock({}))

    def test_chip_text(self):
        v = TankView(1, "АИ-92", Decimal("6230"), Decimal("3270"), 0.623, False)
        self.assertEqual(tank_chip_text(v), "1 · АИ-92 · ▮▮▮▯ 6 230 л · к приёму 3 270 л")
        v = TankView(2, "ДТ", Decimal("6484.5"), Decimal("0"), 0.125, True)
        self.assertEqual(tank_chip_text(v), "2 · ДТ · ▮▯▯▯ 6 485 л · к приёму 0 л")
        v = TankView(2, "ДТ", Decimal("5"), Decimal("0"), 0.12, True)
        self.assertEqual(tank_chip_text(v), "2 · ДТ · ▯▯▯▯ 5 л · к приёму 0 л")
        v = TankView(2, "ДТ", Decimal("100"), Decimal("0"), 1.0, False)
        self.assertIn("▮▮▮▮", tank_chip_text(v))

    def test_two_since_groups_and_bad_volume(self):
        put(self.j, "2026-10-14T10:00:00", "100")
        put(self.j, "2026-10-15T10:05:00", "5.25")
        put(self.j, "2026-10-15T10:06:00", "не число")                    # испорченная запись — пропуск
        put(self.j, "2026-10-15T10:07:00", "1.5", nozzle=2, fuel="АИ-95")
        put(self.j, "2026-10-15T10:08:00", "1.5", nozzle=2, fuel="АИ-95")
        c = cfg([t92(since="2026-10-15T08:00:00"), {"number": 2, "fuel": "АИ-95", "capacity": 10000,
                                                     "volume": 4000}])
        self.assertEqual([v.remaining for v in self.views(c)], [Decimal("6494.75"), Decimal("3997.0")])

    def test_fifty_thousand_rows_fast(self):
        rows = []
        for i in range(50000):
            pump, nozzle = (1, 1) if i % 2 else (1, 2)
            fuel = "АИ-92" if nozzle == 1 else "АИ-95"
            rows.append((f"2026-10-15T10:{i % 60:02d}:00", pump, nozzle, fuel, f"{(i % 997) / 100:.2f}",
                         TECH if i % 10 == 0 else "наличные"))
        self.j.db.executemany("INSERT INTO fills (finished, pump, nozzle, fuel, volume, payment) "
                              "VALUES (?,?,?,?,?,?)", rows)
        self.j.db.commit()
        c = cfg([t92(volume=900000), {"number": 2, "fuel": "АИ-95", "capacity": 900000, "volume": 900000}])
        expect = {1: Decimal(900000), 2: Decimal(900000)}
        for _, _, nozzle, _, vol, pay in rows:
            if pay != TECH:
                expect[nozzle] -= Decimal(vol)
        t0 = time.perf_counter()
        with mock.patch.object(self.j, "volume_groups", wraps=self.j.volume_groups) as groups:
            vs = self.views(c)
        elapsed = time.perf_counter() - t0
        self.assertEqual([v.remaining for v in vs], [expect[1], expect[2]])
        self.assertLessEqual(groups.call_count, 2)      # сгруппированный запрос на резервуар, а не по строкам
        self.assertLess(elapsed, 5)                     # мягкий порог: под нагрузкой прогона время плавает

    def test_demo_config(self):
        c = default_config()
        vs = self.views(c)
        self.assertEqual([(v.number, v.fuel, v.remaining) for v in vs],
                         [(1, "АИ-92", Decimal("6500")), (2, "АИ-95", Decimal("4000")),
                          (3, "ДТ", Decimal("9000"))])


def dt(hm, day="2026-10-15"):
    return datetime.fromisoformat(f"{day}T{hm}:00")


class TankPointTests(unittest.TestCase):
    """Точка отсчёта — поздняя из конфига и базового замера; приёмы после неё."""

    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.tj = TankJournal(self.j)

    def views(self, config):
        return tank_views(config, self.j, {TECH}, 95, tj=self.tj)

    def measure(self, hm, volume, **kw):
        return self.tj.add_measure(Measure(tank=1, at=dt(hm), user="u", volume_l=Decimal(volume), **kw))

    def test_measure_after_since_wins(self):
        put(self.j, "2026-10-15T10:05:00", "10")
        self.measure("10:10", "6400")
        put(self.j, "2026-10-15T10:15:00", "5")
        v = self.views(cfg([t92(since="2026-10-15T10:00:00")]))[0]
        self.assertEqual(v.remaining, Decimal("6395"))

    def test_config_after_measure_wins(self):
        self.measure("10:10", "6400")
        put(self.j, "2026-10-15T10:25:00", "5")
        v = self.views(cfg([t92(volume=7000, since="2026-10-15T10:20:00")]))[0]
        self.assertEqual(v.remaining, Decimal("6995"))

    def test_none_since_loses_to_measure(self):
        self.measure("10:10", "6400")
        self.assertEqual(self.views(cfg([t92()]))[0].remaining, Decimal("6400"))
        self.assertEqual([t.since for t in load_tanks(cfg([t92()]), self.tj)], [dt("10:10")])

    def test_receipt_without_after_adds(self):
        self.measure("10:10", "6400")
        self.tj.add_receipt(Receipt(tank=1, started_at=dt("10:20"), at=dt("10:30"), user="u",
                                    accepted_l=Decimal("1000")))
        self.tj.add_receipt(Receipt(tank=1, started_at=dt("09:00"), at=dt("09:30"), user="u",
                                    accepted_l=Decimal("500")))          # до замера — не считается
        put(self.j, "2026-10-15T10:40:00", "10")
        self.assertEqual(self.views(cfg([t92()]))[0].remaining, Decimal("7390"))

    def test_receipt_with_after_not_added_twice(self):
        aid = self.measure("10:30", "7400")
        self.tj.add_receipt(Receipt(tank=1, started_at=dt("10:20"), at=dt("10:30"), user="u",
                                    accepted_l=Decimal("1000"), after_id=aid))
        self.assertEqual(self.views(cfg([t92()]))[0].remaining, Decimal("7400"))

    def test_unknown_volume_shown_after_measure(self):
        unknown = {"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": None}
        self.assertEqual(self.views(cfg([unknown])), [])
        self.assertFalse(has_stock(cfg([unknown]), self.tj))
        self.measure("10:10", "5000")
        self.assertTrue(has_stock(cfg([unknown]), self.tj))
        self.assertEqual(self.views(cfg([unknown]))[0].remaining, Decimal("5000"))

    def test_sold_between(self):
        put(self.j, "2026-10-15T10:00:00", "10")
        put(self.j, "2026-10-15T10:10:00", "5.5")
        put(self.j, "2026-10-15T10:11:00", "7", payment=TECH)
        put(self.j, "2026-10-15T10:12:00", "99", nozzle=2, fuel="АИ-95")
        put(self.j, "2026-10-15T11:00:00", "3")
        c = cfg([t92()])
        self.assertEqual(sold_between(c, self.j, {TECH}, 1, dt("10:05"), dt("10:30")), Decimal("5.5"))
        self.assertEqual(sold_between(c, self.j, {TECH}, 2, dt("10:05"), dt("10:30")), Decimal(0))

    def test_chip_offline_text(self):
        v = TankView(1, "АИ-92", Decimal("6230"), Decimal("3270"), 0.623, False, offline=True)
        self.assertEqual(tank_chip_text(v), "1 · АИ-92 · нет связи")
        self.assertEqual(tank_chip_text(v, short=True), "1 · АИ-92 · нет связи")

    def test_tip(self):
        v = TankView(1, "АИ-92", Decimal("6230"), Decimal("3270"), 0.623, False, level_mm=1234,
                     water_mm=Decimal(5), water_l=Decimal(12), density=Decimal("745.5"),
                     temperature=Decimal("12.5"), mass_kg=Decimal("4644"), at=datetime(2026, 10, 15, 10, 1, 2),
                     alarms=("Вода в резервуаре",), blocked=True)
        tip = tank_tip(v)
        for t in (tank_chip_text(v), "Уровень 1 234 мм", "Вода 5 мм (12 л)", "Плотность 745,5", "Температура 12,5 °C",
                  "Масса 4 644 кг", "Показания 10:01:02", "Вода в резервуаре", "Заблокирован"):
            self.assertIn(t, tip)
        self.assertEqual(tank_tip(TankView(1, "АИ-92", Decimal(1), Decimal(0), 0.1, False)),
                         tank_chip_text(TankView(1, "АИ-92", Decimal(1), Decimal(0), 0.1, False)))


if __name__ == "__main__":
    unittest.main()


class StockAtTests(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.tj = TankJournal(self.j)

    def stock(self, config, hour, tank=1):
        return stock_at(config, self.j, self.tj, {TECH}, tank, datetime(2026, 10, 15, hour))

    def test_stock_at_from_config_and_base(self):
        c = cfg([t92(since="2026-10-15T08:00:00")])
        put(self.j, "2026-10-15T10:00:00", "10")
        self.tj.add_measure(Measure(tank=1, at=datetime(2026, 10, 15, 12), user="И", volume_l=Decimal(6000)))
        self.tj.add_receipt(Receipt(tank=1, started_at=datetime(2026, 10, 15, 12, 50), at=datetime(2026, 10, 15, 13),
                                    user="И", accepted_l=Decimal(1000)))
        put(self.j, "2026-10-15T14:00:00", "5")
        self.assertEqual(self.stock(c, 11), Decimal("6490"))
        self.assertEqual(self.stock(c, 15), Decimal("6995"))
        self.assertIsNone(self.stock(c, 7))                # раньше since, замеров нет
        self.assertIsNone(self.stock(c, 15, tank=9))       # нет такого резервуара

    def test_stock_at_tech_not_subtracted(self):
        c = cfg([t92(since="2026-10-15T08:00:00")])
        put(self.j, "2026-10-15T10:00:00", "10", payment=TECH)
        put(self.j, "2026-10-15T10:30:00", "4")
        self.assertEqual(self.stock(c, 11), Decimal("6496"))

    def test_stock_at_receipt_with_after_measure_not_added(self):
        c = cfg([t92(since="2026-10-15T08:00:00")])
        after = Measure(tank=1, at=datetime(2026, 10, 15, 13), user="И", volume_l=Decimal(7500), base=False)
        self.tj.add_receipt_with_measures(
            Receipt(tank=1, started_at=datetime(2026, 10, 15, 12), at=datetime(2026, 10, 15, 13), user="И",
                    accepted_l=Decimal(1000)), None, after)
        self.assertEqual(self.stock(c, 14), Decimal("6500"))

    def test_stock_at_unknown_config_uses_base_only(self):
        c = cfg([t92(volume=None)])
        self.assertIsNone(self.stock(c, 15))
        self.tj.add_measure(Measure(tank=1, at=datetime(2026, 10, 15, 12), user="И", volume_l=Decimal(6000)))
        put(self.j, "2026-10-15T13:00:00", "20")
        self.assertIsNone(self.stock(c, 11))
        self.assertEqual(self.stock(c, 15), Decimal("5980"))

    def test_stock_at_old_base_ignored_in_favor_of_later_config(self):
        self.tj.add_measure(Measure(tank=1, at=datetime(2026, 10, 14, 12), user="И", volume_l=Decimal(100)))
        c = cfg([t92(since="2026-10-15T08:00:00")])
        self.assertEqual(self.stock(c, 9), Decimal("6500"))
