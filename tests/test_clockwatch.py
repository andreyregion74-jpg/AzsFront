"""Защита от перевода системного времени (мягкий режим): обнаружение, запись, смена, сменный отчёт, окно."""

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws_helpers import close_ws  # noqa: E402
from azsfront.clockwatch import BACK, JUMP_BACK, JUMP_FORWARD, ClockWatch, clock_events_for, fmt_delta  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.reports.doc import Heading, Table  # noqa: E402
from azsfront.reports.html_out import to_html  # noqa: E402
from azsfront.reports.shift_report import shift_doc, shift_report  # noqa: E402
from azsfront.shift.journal import ShiftJournal  # noqa: E402
from azsfront.shift.model import CounterReading  # noqa: E402
from azsfront.shift.service import ShiftService  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from azsfront.users.journal import UserStore  # noqa: E402
from azsfront.users.model import UserData  # noqa: E402
from azsfront.users.rights import ADMIN, DEFAULTS  # noqa: E402
from azsfront.users.session import Session  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
T0 = datetime(2026, 11, 3, 12, 0, 0).timestamp()


class Clock:
    """Управляемые часы: `wall` — часы Windows (их «переводят»), `mono` — секундомер (идёт только вперёд)."""

    def __init__(self):
        self.wall_value, self.mono_value = T0, 1000.0

    def wall(self):
        return self.wall_value

    def mono(self):
        return self.mono_value

    def tick(self, seconds):                      # время идёт нормально: и часы, и секундомер
        self.wall_value += seconds
        self.mono_value += seconds

    def set_wall(self, seconds):                  # оператор перевёл часы на seconds (секундомер не трогается)
        self.wall_value += seconds


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.journal = Journal(":memory:")
        self.addCleanup(self.journal.close)
        self.clock = Clock()
        self.who = ["Иванов И. И."]
        self.shift = [None]
        self.seen = []
        self.make()

    def make(self):
        self.watch = ClockWatch(self.journal, self.clock.wall, self.clock.mono, user=lambda: self.who[0],
                                shift_id=lambda: self.shift[0], save_every=30)
        self.watch.on_event = self.seen.append
        return self.watch

    def test_quiet_run_has_no_events(self):
        self.assertEqual(self.watch.start(), [])
        for _ in range(300):
            self.clock.tick(1)
            self.assertEqual(self.watch.check(), [])
        self.assertEqual(self.watch.session_events, [])

    def test_small_drift_within_tolerance_is_ignored(self):
        self.watch.start()
        self.clock.tick(10)
        self.clock.set_wall(-40)                       # синхронизация времени по сети: меньше минуты
        self.assertEqual(self.watch.check(), [])

    def test_jump_back_while_running(self):
        self.watch.start()
        self.clock.tick(100)
        self.clock.set_wall(-3 * 3600)
        (event,) = self.watch.check()
        self.assertEqual((event.kind, event.delta_s, event.user), (JUMP_BACK, 3 * 3600, "Иванов И. И."))
        self.assertEqual(event.span, "3 ч")
        self.assertIn("переведено назад", event.message)
        self.assertEqual(self.seen, [event])
        self.clock.tick(5)                             # дальше всё спокойно — одна тревога, а не поток
        self.assertEqual(self.watch.check(), [])

    def test_jump_forward_while_running(self):
        self.watch.start()
        self.clock.set_wall(2 * 3600 + 30 * 60)
        (event,) = self.watch.check()
        self.assertEqual((event.kind, event.delta_s), (JUMP_FORWARD, 9000))
        self.assertEqual(event.span, "2 ч 30 мин")

    def test_two_jumps_two_events(self):
        self.watch.start()
        self.clock.set_wall(-600)
        self.watch.check()
        self.clock.tick(5)
        self.clock.set_wall(-600)
        self.watch.check()
        self.assertEqual([e.kind for e in self.watch.session_events], [JUMP_BACK, JUMP_BACK])

    def test_back_between_runs(self):
        self.watch.start()
        self.clock.tick(3600)
        self.watch.check()                             # отметка обновилась (прошло больше save_every)
        self.watch.stop()
        self.clock.set_wall(-5 * 3600)                 # программу закрыли, часы отвели назад, запустили снова
        again = self.make()
        (event,) = again.start()
        self.assertEqual(event.kind, BACK)
        self.assertAlmostEqual(event.delta_s, 5 * 3600, delta=2)
        self.assertEqual(self.seen, [event])

    def test_no_event_after_normal_restart(self):
        self.watch.start()
        self.clock.tick(120)
        self.watch.stop()
        self.clock.tick(3600)                          # простой часов — это не перевод
        self.assertEqual(self.make().start(), [])

    def test_after_back_detected_no_duplicate_on_next_start(self):
        self.watch.start()
        self.watch.stop()
        self.clock.set_wall(-7200)
        self.make().start()
        self.clock.tick(10)
        again = self.make()
        self.assertEqual(again.start(), [])            # отметка уже в «новом» времени

    def test_last_seen_saved_periodically(self):
        self.watch.start()
        first = self.watch.last_seen()
        self.clock.tick(10)
        self.watch.check()
        self.assertEqual(self.watch.last_seen(), first)          # реже, чем раз в полминуты — база не нагружается
        self.clock.tick(25)
        self.watch.check()
        self.assertEqual(self.watch.last_seen(), self.clock.wall_value)

    def test_events_persist_and_attach_to_shift(self):
        self.watch.start()
        self.clock.set_wall(-900)
        self.watch.check()                             # смены нет — событие без смены
        self.assertEqual(clock_events_for(self.journal, 1), [])
        self.watch.attach_pending(1)                   # открылась смена № 1
        (event,) = clock_events_for(self.journal, 1)
        self.assertEqual((event.kind, event.shift_id, event.span), (JUMP_BACK, 1, "15 мин"))
        self.watch.attach_pending(2)                   # новых нет — вторая смена пустая
        self.assertEqual(clock_events_for(self.journal, 2), [])

    def test_event_in_open_shift_is_tied_at_once(self):
        self.shift[0] = 5
        self.watch.start()
        self.clock.set_wall(-900)
        (event,) = self.watch.check()
        self.assertEqual(event.shift_id, 5)
        self.assertEqual(len(clock_events_for(self.journal, 5)), 1)

    def test_failing_subscriber_does_not_break_watch(self):
        def boom(event):
            raise RuntimeError("x")
        self.watch.on_event = boom
        self.watch.start()
        self.clock.set_wall(-900)
        self.assertEqual(len(self.watch.check()), 1)

    def test_fmt_delta(self):
        self.assertEqual(fmt_delta(40), "40 с")
        self.assertEqual(fmt_delta(45 * 60), "45 мин")
        self.assertEqual(fmt_delta(3 * 3600 + 12 * 60), "3 ч 12 мин")
        self.assertEqual(fmt_delta(86400 + 3600), "1 сут 1 ч")
        self.assertEqual(fmt_delta(-90), "1 мин")

    def test_dst_style_shift_of_local_time_not_an_event(self):
        """Сравниваются секунды от эпохи (UTC): переход на зимнее время часы по эпохе не сдвигает."""
        self.watch.start()
        self.clock.tick(3600)
        self.assertEqual(self.watch.check(), [])


class ShiftHookTest(unittest.TestCase):
    def test_pending_event_goes_to_next_opened_shift(self):
        journal = Journal(":memory:")
        self.addCleanup(journal.close)
        clock = Clock()
        watch = ClockWatch(journal, clock.wall, clock.mono)
        service = ShiftService(journal)
        service.opened_hooks.append(lambda shift: watch.attach_pending(shift.id))
        watch.start()
        clock.set_wall(-1800)
        watch.check()

        class FakeStation:
            nozzles = []

            def pumps(self):
                return []
        shift, _ = service.open(FakeStation(), "Иванов И. И.", "")
        self.assertEqual(len(clock_events_for(journal, shift.id)), 1)


class ReportTest(unittest.TestCase):
    CFG = {"station": "АЗС", "payments": {"Наличные": {"kind": "cash", "default": True},
                                           "технологический отпуск": {"kind": "cash", "tech": True}}}

    def test_inscription_in_shift_report_only_with_events(self):
        journal = Journal(":memory:")
        self.addCleanup(journal.close)
        sj = ShiftJournal(journal)
        shift = sj.open("Иванов И.И.", "123", "2026-11-03T08:00:00")
        sj.set_counters(shift.id, "start", [CounterReading(1, 1, "АИ-95", Decimal("100"))])
        sj.set_counters(shift.id, "end", [CounterReading(1, 1, "АИ-95", Decimal("100"))])
        shift = sj.close(shift.id, "Иванов И.И.", "123", "2026-11-03T20:00:00", True, 1)
        now = datetime(2026, 11, 3, 21, 0)
        clean = shift_doc(shift_report(sj, journal, self.CFG, shift, now), "АЗС", config=self.CFG)
        self.assertNotIn("системное время", to_html(clean))

        clock = Clock()
        watch = ClockWatch(journal, clock.wall, clock.mono, user=lambda: "Петров П. П.", shift_id=lambda: shift.id)
        watch.start()
        clock.set_wall(-2 * 3600)
        watch.check()
        report = shift_report(sj, journal, self.CFG, shift, now)
        self.assertEqual(len(report.clock_events), 1)
        doc = shift_doc(report, "АЗС", config=self.CFG)
        first = doc.sections[0]
        self.assertIsInstance(first, Heading)                           # надпись — в самом начале отчёта
        self.assertIn("ВНИМАНИЕ", first.text)
        table = doc.sections[1]
        self.assertIsInstance(table, Table)
        self.assertTrue(all(r.alarm for r in table.rows))               # красные строки
        html = to_html(doc)
        for text in ("системное время", "Время переведено назад", "2 ч", "Петров П. П."):
            self.assertIn(text, html)
        self.assertIn("color:#c00", html)


class MenuAndWorkstationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = migrate(default_config())[0]
        self.journal = Journal(self.root / "journal.sqlite3")
        self.addCleanup(self.journal.db.close)
        store = UserStore(self.journal)
        admin = store.add(None, UserData("Админов А. А.", ADMIN, DEFAULTS[ADMIN]), "1", "1")
        self.session = Session(store)
        self.session.login_trusted(admin.id)
        self.menu = MainMenu(Station(self.cfg, self.journal), self.cfg, self.journal, self.root / "config.json",
                             session=self.session)
        self.addCleanup(self.menu.close)

    def test_event_goes_to_user_log_and_workstation_message(self):
        clock = Clock()
        clock.wall_value = time.time()                           # от настоящего «сейчас»: меню уже сделало отметку в базе
        watch = self.menu.clockwatch
        watch.wall, watch.mono = clock.wall, clock.mono          # управляемые часы вместо настоящих
        watch.start()
        w = self.menu._show_workstation() or self.menu.workstation
        clock.set_wall(-3600)
        (event,) = watch.check()
        w.tick()
        key = f"clock:{event.id}"
        self.assertTrue(w.board.has(key))
        message = next(m for m in w.board.active(w.clock()) if m.key == key)
        self.assertEqual(message.level, Level.RED)
        self.assertIn("Админов А. А.", message.text)
        self.assertIn("назад на 1 ч", message.text)
        logged = [e for e in self.session.store.events("0000", "9999") if e.event == "Изменение системного времени"]
        self.assertEqual(len(logged), 1)
        w.tick()                                                  # повторно не публикуется
        self.assertEqual(sum(1 for m in w.board.history() if m.key == key), 1)

    def test_workstation_without_watch_works(self):
        cfg = runtime(self.cfg)
        journal = Journal(":memory:")
        self.addCleanup(journal.close)
        w = Workstation(Station(cfg, journal), cfg, journal)
        self.addCleanup(close_ws, w)
        w.tick()


if __name__ == "__main__":
    unittest.main()
