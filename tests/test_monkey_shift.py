"""«Обезьяна» со сменой: действия «смена: закрыть / открыть / цены ГСМ / движение наличных» (из главного меню) и
правило 11 «Смена» (нет заказа в линию при закрытой смене, у закрытой смены есть отчёт, сверка счётчиков в норме)."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from azsfront.controller import Order  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.testing import actions, rules  # noqa: E402
from azsfront.testing.harness import Harness  # noqa: E402
from azsfront.testing.monkey import run_monkey  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
D = Decimal
NAMES = ("смена: закрыть", "смена: открыть", "смена: цены ГСМ", "смена: движение наличных", "смена: отчёты")


def act(name):
    return next(a for a in actions.ALL_ACTIONS if a.name == name)


class ShiftRuleTests(unittest.TestCase):
    def make(self, seed=3):
        h = Harness("demo", seed)
        self.addCleanup(h.close)
        return h

    def run_action(self, h, name, plan=None):
        h.rng.begin()
        h.shift_plan = dict(plan or {})
        a = act(name)
        self.assertTrue(a.can(h), name)
        text = a.run(h, h.rng)
        h.wait_idle()
        return text

    def close_shift(self, h):
        """Закрыть смену действием (Z — ДА; смену ККТ демо-смена не открывала — окно закрывает без Z; движение
        наличных верное) — правило 11 ещё не проверялось."""
        text = self.run_action(h, "смена: закрыть", {"z": "yes", "cash_ok": True})
        self.assertFalse(h.menu.shift.is_open, text)
        self.assertTrue(actions.on_ws(h), "после действия — снова «Управление»")
        return h.menu.shift.sj.last_closed()

    def test_actions_listed(self):
        names = {a.name for a in actions.ALL_ACTIONS}
        for name in NAMES:
            self.assertIn(name, names)
        for profile in actions.PROFILES:                    # смена — редко: доли процента … пара процентов
            acts = actions.profile_actions(profile)
            total = sum(a.weight for a in acts)
            share = sum(a.weight for a in acts if a.name in ("смена: закрыть", "смена: движение наличных")) / total
            self.assertLess(share, 0.02, profile)

    def test_rule_in_check_all(self):
        self.assertIn(rules.check_shift, rules.ALL_RULES)

    def test_first_shift_has_start_counters(self):
        h = self.make()
        cur = h.menu.shift.current()
        self.assertIsNotNone(cur)
        self.assertTrue(all(c["start"] is not None for c in h.menu.shift.sj.counters(cur.id)))

    def test_close_and_open_through_menu_clean(self):
        h = self.make()
        shift = self.close_shift(h)
        self.assertTrue(shift.report_path and Path(shift.report_path).exists())
        self.assertEqual(rules.check_shift(h), [])
        self.run_action(h, "смена: открыть", {"open": True})
        self.assertTrue(h.menu.shift.is_open)
        self.assertTrue(actions.on_ws(h))
        self.assertEqual(rules.check_shift(h), [])

    def test_reports_action_walks_all(self):
        h = self.make()
        text = self.run_action(h, "смена: отчёты")
        self.assertEqual(text, "отчётов: 6")
        self.assertTrue(actions.on_ws(h), "после действия — снова «Управление»")
        self.assertIs(h.menu.shift_page.inner.currentWidget(), h.menu.shift_page.main)
        self.assertEqual(h.menu.shift_page.reports_page.picked, "discounts")      # прошёл до последнего

    def test_exit_refused_does_nothing(self):
        h = self.make()
        nz = h.station.find(1, 1)
        nz.order = Order(PresetKind.VOLUME, D("10"), nz.price, held=True)     # операция: выход запрещён
        text = self.run_action(h, "смена: закрыть", {"z": "yes", "cash_ok": True})
        nz.order = None
        self.assertTrue(h.menu.shift.is_open)
        self.assertTrue(actions.on_ws(h))
        self.assertIn("выход", text)

    def test_order_sent_while_closed_is_finding(self):
        h = self.make()
        self.close_shift(h)
        self.assertEqual(rules.check_shift(h), [])
        nz = h.station.find(1, 1)
        nz.order = Order(PresetKind.VOLUME, D("10"), nz.price)                # «в линии» при закрытой смене
        found = rules.check_shift(h)
        nz.order = None
        self.assertEqual([f.rule for f in found], [11])
        self.assertIn("закрыта", found[0].text)

    def test_preset_while_closed_is_event(self):
        """Доза ушла в колонку при закрытой смене — находка в момент команды, даже если к концу шага заказа нет."""
        h = self.make()
        self.close_shift(h)
        nz = h.station.find(1, 1)
        h.station.sales_open = lambda: True                 # мимо окна и мимо запрета станции (оба при закрытой смене откажут)
        h.station.preset(nz, PresetKind.VOLUME, D("5"))
        if nz.order.held:
            h.station.allow(nz)                             # «Пуск»: доза уходит в колонку
        nz.order = None
        found = rules.check_shift(h)
        self.assertTrue(found and all(f.rule == 11 for f in found), found)
        self.assertIn("«preset»", found[0].text)

    def test_preset_while_open_no_event(self):
        h = self.make()
        nz = h.station.find(1, 1)
        h.station.preset(nz, PresetKind.VOLUME, D("5"))
        if nz.order.held:
            h.station.allow(nz)
        self.assertEqual(h.take_events(11), [])

    def test_closed_shift_without_report_is_finding(self):
        h = self.make()
        svc = h.menu.shift
        svc.read_end(h.station)
        svc.close(False, None)                              # мимо окна: отчёта нет
        found = rules.check_shift(h)
        self.assertEqual([f.rule for f in found], [11])
        self.assertIn("отчёт", found[0].text)

    def _spoil_end(self, h, shift, pump=1, nozzle=1, add="5"):
        sj = h.menu.shift.sj
        end = next(c["end"] for c in sj.counters(shift.id) if c["pump"] == pump and c["nozzle"] == nozzle)
        with sj.lock:
            sj.db.execute('UPDATE shift_counters SET "end" = ? WHERE shift_id = ? AND pump = ? AND nozzle = ?',
                          (str(end + D(add)), shift.id, pump, nozzle))
            sj.db.commit()

    def test_reconcile_bad_is_finding(self):
        h = self.make()
        shift = self.close_shift(h)
        self._spoil_end(h, shift)
        found = rules.check_shift(h)
        self.assertEqual([f.rule for f in found], [11])
        self.assertIn("ТРК 1 пист. 1", found[0].text)
        self.assertEqual(rules.check_shift(h), [])          # смена проверяется один раз

    def test_tainted_nozzle_excluded(self):
        h = self.make()
        shift = self.close_shift(h)
        h.shift_dirty.setdefault(shift.id, {})[(1, 1)] = "доза с пульта"
        self._spoil_end(h, shift)
        self.assertEqual(rules.check_shift(h), [])

    def test_bmu_taints_open_shift(self):
        h = self.make()
        nz = h.station.find(1, 1)
        rules.taint(h, nz, "доза с пульта")
        self.assertIn((1, 1), h.shift_dirty[h.menu.shift.current().id])

    def test_rebuilt_shift_excluded(self):
        h = self.make()
        sid = h.menu.shift.current().id
        h.menu.apply_config(h.menu.config)                  # «Параметры → Сохранить» посреди смены
        self.assertIn(sid, h.shift_rebuilt)

    def test_settle_closes_shift(self):
        from azsfront.testing.monkey import settle
        h = self.make()
        h.rng.begin()
        settle(h)
        self.assertFalse(h.menu.shift.is_open)
        self.assertTrue(actions.on_ws(h))
        self.assertEqual([(f.rule, f.text) for f in rules.check_all(h)], [])


    def test_settle_clears_pending_kassa_failure(self):
        """«касса: отказ» в конце прогона: отложенный отказ не должен сорвать закрытие смены в settle."""
        from azsfront.testing.monkey import settle
        h = self.make()
        h.menu.kassa.kassa.fail_next("no_paper")
        h.rng.begin()
        settle(h)
        self.assertFalse(h.menu.shift.is_open)
        self.assertEqual([(f.rule, f.text) for f in rules.check_all(h)], [])


class ShiftRun(unittest.TestCase):
    def test_short_run_with_shift_no_findings(self):
        weights = {"смена: закрыть": 20, "смена: открыть": 40, "смена: цены ГСМ": 10, "смена: движение наличных": 10}
        acts = [replace(a, weight=weights.get(a.name, a.weight)) for a in actions.profile_actions("mixed")]
        r = run_monkey("demo", seed=21, steps=150, actions=acts, out_dir=None, profile="mixed")
        self.assertEqual([(f.rule, f.text) for f in r.findings], [])
        self.assertFalse(r.hung)
        self.assertGreaterEqual(r.stats["смен закрыто"], 1)
        self.assertEqual(r.stats["смен закрыто"], r.stats["с отчётом"])
        self.assertGreaterEqual(r.counts.get("смена: закрыть", 0), 1)


if __name__ == "__main__":
    unittest.main()
