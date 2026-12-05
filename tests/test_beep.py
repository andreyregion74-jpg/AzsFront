"""Короткий звуковой сигнал при снятии пистолета."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws_helpers import close_ws  # noqa: E402
from azsfront.bases import ws_settings  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import NozzleStatus, State  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui import sound  # noqa: E402
from azsfront.ui.settings.pages_general import ControlPage  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


def up(state=State.CALLING):
    return NozzleStatus(state, nozzle_up=True)


def down():
    return NozzleStatus(State.IDLE, nozzle_up=False)


class StationEventTest(unittest.TestCase):
    def setUp(self):
        self.st = Station(default_config(), Journal(":memory:"))
        self.addCleanup(self.st.journal.close)
        self.st.poll_once()
        self.nz = self.st.nozzles[0]
        self.nz.status = down()
        self.events = []
        self.st.on_event = lambda kind, data: self.events.append(kind)

    def lifted(self):
        return self.events.count("nozzle_up")

    def test_lift_gives_one_event(self):
        self.st._update(self.nz, up())
        self.assertEqual(self.lifted(), 1)
        self.st._update(self.nz, up(State.FUELING))          # кран остаётся снятым — повторного сигнала нет
        self.assertEqual(self.lifted(), 1)

    def test_hang_and_lift_again(self):
        self.st._update(self.nz, up())
        self.st._update(self.nz, down())
        self.st._update(self.nz, up())
        self.assertEqual(self.lifted(), 2)

    def test_hanging_up_is_silent(self):
        self.nz.status = up()
        self.st._update(self.nz, down())
        self.assertEqual(self.lifted(), 0)

    def test_link_appearing_with_lifted_nozzle_is_silent(self):
        self.nz.status = NozzleStatus(State.OFFLINE)
        self.st._update(self.nz, up())
        self.assertEqual(self.lifted(), 0)


class WorkstationTest(unittest.TestCase):
    def make(self, beep=None):
        cfg = runtime(migrate(default_config())[0])
        if beep is not None:
            cfg.setdefault("workstation", {})["beep_on_lift"] = beep
        journal = Journal(":memory:")
        self.addCleanup(journal.close)
        st = Station(cfg, journal)
        w = Workstation(st, cfg, journal)
        self.addCleanup(close_ws, w)
        st.poll_once()
        return st, w

    def lift(self, st):
        nz = st.nozzles[0]
        nz.status = down()
        st._update(nz, up())
        app.processEvents()

    def test_beep_on_lift(self):
        st, _w = self.make()
        with mock.patch.object(sound, "beep") as beep:
            self.lift(st)
        beep.assert_called_once()

    def test_no_beep_when_disabled(self):
        st, _w = self.make(beep=False)
        with mock.patch.object(sound, "beep") as beep:
            self.lift(st)
        beep.assert_not_called()

    def test_default_is_on(self):
        self.assertTrue(ws_settings({})["beep_on_lift"])


class SoundTest(unittest.TestCase):
    def test_silent_without_screen(self):
        self.assertFalse(sound.beep())                         # offscreen — тишина

    def test_one_signal_at_a_time(self):
        with mock.patch.object(sound, "_silent", return_value=False), \
                mock.patch.object(sound, "_play") as play:
            self.assertTrue(sound.beep())
            self.assertFalse(sound.beep())                     # прошлый ещё «звучит» (_play не снял блокировку)
            sound._busy.release()
            self.assertTrue(sound.beep())
            sound._busy.release()
        self.assertEqual(play.call_count, 2)


class SettingTest(unittest.TestCase):
    def test_checkbox_writes_config(self):
        page = ControlPage()
        self.addCleanup(page.deleteLater)
        cfg = migrate(default_config())[0]
        page.load(cfg)
        self.assertTrue(page.beep_on_lift.isChecked())
        page.beep_on_lift.setChecked(False)
        self.assertFalse(cfg["workstation"]["beep_on_lift"])


if __name__ == "__main__":
    unittest.main()
