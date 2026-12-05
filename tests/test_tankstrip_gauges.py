"""Полоса резервуаров по уровнемеру, тревоги на доске, блокировка резервуара (offscreen)."""

import os
import sys
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Station, default_config  # noqa: E402
from azsfront.levels.alarms import Alarm  # noqa: E402
from azsfront.levels.base import TankReading  # noqa: E402
from azsfront.levels.journal import TankJournal  # noqa: E402
from azsfront.levels.service import GaugeService  # noqa: E402
from azsfront.levels.views import views_from_readings  # noqa: E402
from azsfront.tanks import TankView, tank_chip_lines, tank_level_text  # noqa: E402
from azsfront.ui.tankstrip import TankStrip, _chip_style  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402
from tests.test_gauge_service import FakeGauge  # noqa: E402
from tests.test_workstation import _journal, tearDownModule  # noqa: E402,F401

app = qapp()


def rd(tank=1, **kw):
    return TankReading(tank=tank, at=datetime(2026, 10, 21, 12, 0, 0), **kw)


def make(readings):
    cfg = default_config()
    st = Station(cfg, _journal())
    tj = TankJournal(st.journal)
    svc = GaugeService([FakeGauge(readings, tanks=(1,))], cfg)
    w = Workstation(st, cfg, st.journal, gauges=svc, tank_journal=tj)
    w.resize(1280, 1024)
    w.show()
    app.processEvents()
    return st, w, svc, tj


class ViewsTest(unittest.TestCase):
    def test_views_from_readings_flags(self):
        cfg = {"tanks": [{"number": 2, "fuel": "АИ-95", "capacity": 10000},
                         {"number": 1, "fuel": "АИ-92", "capacity": 10000, "low": 2000}]}
        rs = {1: rd(1, volume_l=D(1500), level_mm=D(300)), 2: rd(2, ok=False)}
        al = [Alarm(1, "water", "вода"), Alarm(1, "offline", "нет"), Alarm(2, "offline", "нет")]
        v = views_from_readings(cfg, rs, al, {1}, 95)
        self.assertEqual([x.number for x in v], [2, 1])
        self.assertTrue(v[0].offline)
        self.assertFalse(v[0].low)
        self.assertEqual(v[0].alarms, ())
        self.assertFalse(v[1].offline)
        self.assertTrue(v[1].low and v[1].blocked)
        self.assertEqual(v[1].alarms, ("вода",))
        self.assertEqual(v[1].to_receive, D(8000))
        self.assertAlmostEqual(v[1].level, 0.15)
        self.assertEqual(v[1].level_mm, D(300))

    def test_no_measure_on_math_gauge(self):
        """Резервуар на математическом уровнемере без остатка (нет замера) — плашка «нет замера», не пропуск;
        резервуар на настоящем уровнемере без показаний (ещё не опрошен) — по-прежнему пропуск."""
        cfg = {"tanks": [{"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": None},
                         {"number": 2, "fuel": "ДТ", "capacity": 10000}],
               "levelgauges": [{"name": "Струна", "type": "strunaplus", "tanks": [{"tank": 2}]}]}
        v = views_from_readings(cfg, {}, [], set(), 95)
        self.assertEqual([x.number for x in v], [1])
        self.assertTrue(v[0].no_measure)
        self.assertFalse(v[0].low or v[0].offline)
        self.assertEqual(v[0].to_receive, D(0))


class ChipTest(unittest.TestCase):
    def test_chip_colors_priority(self):
        def view(**kw):
            return TankView(1, "АИ-92", D(1000), D(0), 0.5, **{"low": False, **kw})
        s = [_chip_style(view()), _chip_style(view(low=True)), _chip_style(view(alarms=("x",), low=True)),
             _chip_style(view(blocked=True, alarms=("x",))), _chip_style(view(offline=True, blocked=True))]
        # карточка: обычная / красная (мало, тревога) / серая (заблокирован); нет связи — пунктирный стакан
        self.assertEqual(len(set(s)), 3)
        self.assertEqual(s[1], s[2])
        self.assertEqual(s[3], s[4])
        self.assertNotEqual(s[0], s[1])
        strip = TankStrip()
        strip.set_views([view(offline=True, blocked=True), view(blocked=True, alarms=("x",)),
                         view(alarms=("x",), low=True), view(low=True), view()])
        self.assertEqual([c.styleSheet() for c in strip.chips], [s[4], s[3], s[2], s[1], s[0]])


class ChipLinesTest(unittest.TestCase):
    """Блок резервуара в две строки: «1 · АИ-92 · 1 234 мм» / полоска «6 500 л · к приёму 3 000 л»."""

    def view(self, **kw):
        return TankView(1, "АИ-92", D(6500), D(3000), 0.6, **{"low": False, **kw})

    def test_chip_lines(self):
        self.assertEqual(tank_chip_lines(self.view()), ("1 · АИ-92", "6 500 л · к приёму 3 000 л"))
        self.assertEqual(tank_chip_lines(self.view(), short=True), ("1 · АИ-92", "6 500 л"))
        self.assertEqual(tank_chip_lines(self.view(offline=True)), ("1 · АИ-92", "нет связи"))
        self.assertEqual(tank_chip_lines(self.view(no_measure=True)), ("1 · АИ-92", "нет замера"))
        self.assertEqual(tank_chip_lines(self.view(no_measure=True), short=True), ("1 · АИ-92", "нет замера"))

    def test_no_measure_chip(self):
        strip = TankStrip()
        strip.set_views([self.view(no_measure=True)])
        self.assertEqual(strip.chips[0].text(), "1 · АИ-92\nнет замера")
        self.assertFalse(strip.chips[0].bar)              # полоски уровня нет: уровень неизвестен
        self.assertIn("нет замера", strip.chips[0].toolTip())

    def test_level_text(self):
        self.assertEqual(tank_level_text(self.view(level_mm=D(1234))), "1 234 мм")
        self.assertEqual(tank_level_text(self.view()), "")
        self.assertEqual(tank_level_text(self.view(level_mm=D(1234), offline=True)), "")

    def test_level_mm_in_chip(self):
        strip = TankStrip()
        strip.set_views([self.view(level_mm=D(1234)), self.view(), self.view(level_mm=D(900), offline=True)])
        t = [c.text() for c in strip.chips]
        self.assertEqual(t[0], "1 · АИ-92 · 1 234 мм\n6 500 л · к приёму 3 000 л")
        self.assertNotIn("мм", t[1])
        self.assertIn("нет связи", t[2])
        self.assertNotIn("мм", t[2])


class WorkstationGaugeTest(unittest.TestCase):
    def test_reading_event_updates_strip(self):
        st, w, svc, tj = make([rd(volume_l=D(6485), level_mm=D(1000))])
        svc.poll_once(force=True)
        app.processEvents()
        self.assertIn("6 485 л", w.tank_strip.chips[0].text())
        close_ws(w)

    def test_strip_shows_tanks_without_measure(self):
        """Конфиг как у станции после переноса: остаток неизвестен, замеров нет — полоса видна, «нет замера»."""
        cfg = default_config()
        for t in cfg["tanks"]:
            t["volume"] = None
        st = Station(cfg, _journal())
        tj = TankJournal(st.journal)
        from azsfront.levels.service import make_gauge_service
        svc = make_gauge_service(cfg, st.journal, tj, set())
        w = Workstation(st, cfg, st.journal, gauges=svc, tank_journal=tj)
        w.resize(1280, 1024)
        w.show()
        svc.poll_once(force=True)
        w.refresh_tanks(0.0)
        app.processEvents()
        self.assertTrue(w.tank_strip.isVisible())
        self.assertEqual(len(w.tank_strip.chips), len(cfg["tanks"]))
        self.assertTrue(all("нет замера" in c.text() for c in w.tank_strip.chips))
        close_ws(w)

    def test_alarm_posts_and_clears_board(self):
        st, w, svc, tj = make([rd(water_mm=D(60)), rd(water_mm=D(0))])
        svc.poll_once(force=True)
        app.processEvents()
        self.assertTrue(w.board.has("tank:1:water"))
        svc.poll_once(force=True)
        app.processEvents()
        self.assertFalse(w.board.has("tank:1:water"))
        close_ws(w)

    def test_right_click_menu_blocks(self):
        st, w, svc, tj = make([rd(volume_l=D(5000))])
        svc.poll_once(force=True)
        app.processEvents()
        with mock.patch.object(Workstation, "ask_yes", staticmethod(lambda p, t: True)):
            w.toggle_tank_block(1)
        self.assertEqual(tj.blocked(), {1})
        self.assertEqual(st.blocked_tanks, {1})
        view = w.posts.view_of(1)
        self.assertIn("резервуар 1 заблокирован", view.problem)
        w.toggle_tank_block(1)                              # снятие — без вопроса
        self.assertEqual(tj.blocked(), set())
        self.assertEqual(st.blocked_tanks, set())
        self.assertNotIn("заблокирован", w.posts.view_of(1).problem)
        close_ws(w)

    def test_block_declined(self):
        st, w, svc, tj = make([rd(volume_l=D(5000))])
        with mock.patch.object(Workstation, "ask_yes", staticmethod(lambda p, t: False)):
            w.toggle_tank_block(1)
        self.assertEqual(tj.blocked(), set())
        close_ws(w)

    def test_fill_triggers_refresh(self):
        st, w, svc, tj = make([rd(volume_l=D(5000))])
        with mock.patch.object(svc, "refresh") as ref:
            w._on_event("fill", (None, {}))
        ref.assert_called()
        close_ws(w)

    def test_block_write_error_shown(self):
        st, w, svc, tj = make([rd(volume_l=D(5000))])
        with mock.patch.object(tj, "block", side_effect=RuntimeError("диск")),                 mock.patch.object(Workstation, "ask_yes", staticmethod(lambda p, t: True)),                 mock.patch("traceback.print_exc"):
            w.toggle_tank_block(1)
        self.assertTrue(w.board.has("tank:1:block"))
        self.assertEqual(st.blocked_tanks, set())
        close_ws(w)

    def test_shutdown_detaches(self):
        st, w, svc, tj = make([rd(water_mm=D(60))])
        w.shutdown()
        got = []
        w.gauge_events.connect(lambda k, d: got.append(k))
        svc.poll_once(force=True)
        app.processEvents()
        self.assertEqual(got, [])
        self.assertFalse(w.board.has("tank:1:water"))
        close_ws(w)


if __name__ == "__main__":
    unittest.main()
