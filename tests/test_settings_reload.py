"""Применение настроек без перезапуска программы (выключить устройства, собрать заново, включить)."""

import copy
import threading
import time
import os
import sys
import tempfile
import unittest
from unittest import mock
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QMessageBox  # noqa: E402

from azsfront.controller import EMERGENCY_CHECK, Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.ui import mainmenu  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.workstation import active_operations  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
_journals: list = []


def tearDownModule():
    while _journals:
        _journals.pop().close()


class Reload(unittest.TestCase):
    def setUp(self):
        self.msgs = []
        self._info, self._warn = QMessageBox.information, QMessageBox.warning
        QMessageBox.information = lambda *a, **k: self.msgs.append(a[2])
        QMessageBox.warning = lambda *a, **k: self.msgs.append(a[2])
        cfg = default_config()
        j = Journal(":memory:")
        _journals.append(j)
        self.st = Station(cfg, j)
        self.st.start()
        self.m = MainMenu(self.st, cfg, j, Path(tempfile.gettempdir()) / "nope-config.json")
        self.cfg = cfg

    def tearDown(self):
        QMessageBox.information, QMessageBox.warning = self._info, self._warn
        self.m._closed = True
        if self.m.workstation is not None:
            self.m.workstation.shutdown()
        self.m.gauges.stop()
        self.m.station.stop()
        self.m.close()

    def new_cfg(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["station"] = "АЗС №7"
        cfg["lines"][0]["nozzles"].append({"addr": 9, "pump": 9, "number": 1, "fuel": "АИ-92", "price": "60.00"})
        return cfg

    def test_applies_without_restart(self):
        self.m._show_workstation()
        old_ws = self.m.workstation
        self.m.settings_saved(self.new_cfg())
        self.assertIsNot(self.m.station, self.st)
        self.assertTrue(self.st._stop.is_set())                     # старый опрос остановлен
        self.assertFalse(self.st._thread.is_alive())
        self.assertFalse(any(ln.connected for ln in self.st.lines))  # порты старой станции закрыты
        self.assertTrue(self.m.station._thread.is_alive())          # новый опрос идёт
        self.assertIn(9, self.m.station.pumps())
        self.assertIsNone(self.m.workstation)                       # «Управление» соберётся заново
        with self.assertRaises(RuntimeError):
            old_ws._pool.submit(lambda: None)
        self.assertEqual(self.m.title.text(), "АЗС №7")
        self.m._show_workstation()
        self.assertIs(self.m.workstation.station, self.m.station)
        self.assertEqual(self.msgs, [])

    def test_waits_for_operations(self):
        nz = self.st.find(1, 1)
        self.m.shift.sj.open("Иванов И. И.", "", "2026-10-25T08:00:00")    # при закрытой смене станция заказ не берёт
        self.st.preset(nz, PresetKind.VOLUME, Decimal("10"))       # заказ ждёт «Пуск» — операция идёт
        self.assertTrue(active_operations(self.st))
        self.m.settings_saved(self.new_cfg())
        self.assertIs(self.m.station, self.st)                      # не применено
        self.assertIn("применятся", self.msgs[-1])
        self.assertIsNotNone(self.m._pending)
        self.m._show_workstation()                       # операция ещё идёт — по-прежнему старые
        self.assertIs(self.m.station, self.st)
        self.st.cancel(nz)
        self.m.back_to_menu()
        self.m._show_workstation()                       # операций нет — применились
        self.assertIsNot(self.m.station, self.st)
        self.assertIsNone(self.m._pending)
        self.assertIn(9, self.m.station.pumps())

    def test_settings_window_sees_pending_and_warnings(self):
        made = []
        pending = self.new_cfg()

        class Fake:                                                 # окно «Параметры системы»: «Сохранить»
            def __init__(self, parent, config, path, warnings=None, shift_open=False, applied_fuels=None, **kw):
                made.append((config, list(warnings or [])))
                self.cfg = pending

            def exec(self):
                return 1

        self.m.warnings = ["перевод старого файла"]
        nz = self.st.find(1, 1)
        self.m.shift.sj.open("Иванов И. И.", "", "2026-10-25T08:00:00")
        self.st.preset(nz, PresetKind.VOLUME, Decimal("10"))       # операция идёт — сохранённое ждёт
        with mock.patch.object(mainmenu, "SettingsWindow", Fake):
            self.m.open_settings()
            self.assertEqual(made[0], (self.cfg, ["перевод старого файла"]))
            self.assertEqual(self.m.warnings, [])                   # файл переписан — предупреждения сняты
            self.assertIs(self.m._pending, pending)
            self.assertIs(self.m.station, self.st)
            self.m.open_settings()                                  # повторно — видно ждущие настройки
        self.assertIs(made[1][0], pending)
        self.assertEqual(made[1][1], [])
        self.st.cancel(nz)

    def test_operator_blocks_survive_rebuild(self):
        self.st.block(1)                                            # «Стоп» поста / «СТОП ВСЕ»
        self.st.disable(3)                                          # отключён от опроса
        cfg = self.new_cfg()
        cfg["lines"][1]["nozzles"] = [n for n in cfg["lines"][1]["nozzles"] if n["pump"] != 3]
        cfg["lines"][1]["nozzles"].append({"addr": 3, "pump": 4, "number": 1, "fuel": "ДТ", "price": "74.90"})
        self.st.block(2)
        self.st.unblock(2)
        self.assertTrue(self.m.apply_config(cfg))
        new = self.m.station
        self.assertEqual(new.blocked, {1})                          # ТРК 3 больше нет — флаги не переносятся
        self.assertEqual(new.disabled, set())
        self.m.apply_config(self.new_cfg())                         # ТРК 3 снова есть, но флаг уже потерян с ней
        self.assertEqual(self.m.station.blocked, {1})
        self.m.station.disable(3)
        self.m.apply_config(self.new_cfg())
        self.assertEqual(self.m.station.disabled, {3})

    def test_failed_apply_keeps_saved_config_for_settings(self):
        bad = self.new_cfg()
        bad["lines"][0]["protocol"] = "нет-такого"
        self.assertFalse(self.m.apply_config(bad))
        self.assertIs(self.m.config, self.cfg)                      # работает старое
        made = []

        class Fake:
            def __init__(self, parent, config, path, warnings=None, shift_open=False, applied_fuels=None, **kw):
                made.append(config)
                self.cfg = config

            def exec(self):
                return 0

        with mock.patch.object(mainmenu, "SettingsWindow", Fake):
            self.m.open_settings()
        self.assertIs(made[0], bad)                                 # окно — с записанным в файл
        good = self.new_cfg()
        self.assertTrue(self.m.apply_config(good))
        with mock.patch.object(mainmenu, "SettingsWindow", Fake):
            self.m.open_settings()
        self.assertIs(made[1], good)

    def test_emergency_reminder_postpones_apply(self):
        self.m._show_workstation()
        ws = self.m.workstation
        nz = self.st.find(1, 1)
        ws._on_event("fill", (nz, {"counter_check": EMERGENCY_CHECK, "cash_return": Decimal("100")}))
        self.assertTrue(ws.board.has("emergency:1"))
        self.m.settings_saved(self.new_cfg())
        self.assertIs(self.m.station, self.st)                      # «верните клиенту» не теряется
        self.assertIn("верните клиенту", self.msgs[-1])
        self.m.back_to_menu()
        self.m._show_workstation()
        self.assertIs(self.m.station, self.st)
        ws.tick(ws.clock() + 61)                                    # напоминание снято
        self.m.back_to_menu()
        self.m._show_workstation()
        self.assertIsNot(self.m.station, self.st)
        self.assertIsNone(self.m._pending)

    def test_bad_config_keeps_working(self):
        bad = self.new_cfg()
        bad["lines"][0]["protocol"] = "нет-такого"
        self.assertFalse(self.m.apply_config(bad))
        self.assertIs(self.m.station, self.st)
        self.assertTrue(self.st._thread.is_alive())
        self.assertIn("старыми настройками", self.msgs[-1])


class SlowStop(unittest.TestCase):
    """Остановка станции, когда опрос завис на медленной линии: порт не переоткрывается после stop()."""

    def test_no_line_reopened_after_stop(self):
        j = Journal(":memory:")
        _journals.append(j)
        st = Station(default_config(), j)
        st.retry_pause = 0
        slow, other = st.lines
        inside = threading.Event()
        orig = slow.driver.poll

        def poll(addr):
            inside.set()
            time.sleep(2)
            return orig(addr)
        slow.driver.poll = poll
        opened = []
        real_open = other.transport.open
        other.transport.open = lambda: (opened.append(time.monotonic()), real_open())
        events = []
        st.start()
        st.on_event = lambda kind, data: events.append(kind)
        self.assertTrue(inside.wait(5))
        other.connected = False                                     # следующий круг опроса открыл бы её снова
        opened.clear()
        st.stop()
        self.assertFalse(st._thread.is_alive())
        stopped_at = time.monotonic()
        events.clear()
        time.sleep(0.3)
        self.assertEqual(opened, [])
        self.assertFalse(any(ln.connected for ln in st.lines))
        other.open()                                                # выключенная линия порт не берёт
        self.assertFalse(other.connected)
        self.assertEqual(opened, [])
        self.assertEqual(events, [])
        self.assertLess(time.monotonic() - stopped_at, 3)          # stop() не ждёт круг опроса (запас под нагрузку)


if __name__ == "__main__":
    unittest.main()
