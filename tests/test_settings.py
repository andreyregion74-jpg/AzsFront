"""Сохранение окна «Параметры системы», замена старого окна в меню и доставка настроек линии до драйвера."""

import json
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtWidgets import QMessageBox  # noqa: E402

from azsfront.controller import Journal, Station  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui import mainmenu  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from test_stationcfg import new_cfg, user_like_config  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

_journals: list = []                    # закрываются после модуля — без ResourceWarning в выводе


def _journal(path: str = ":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()


class SaveBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.wins = []

    def tearDown(self):
        for w in self.wins:
            w.close()
            w.deleteLater()
        self.tmp.cleanup()

    def make(self, cfg, write=True):
        if write:
            self.path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        w = SettingsWindow(None, cfg, self.path)
        self.wins.append(w)
        return w

    def backups(self):
        return sorted(Path(self.tmp.name).glob("config.*.bak.json"))


class SaveTests(SaveBase):
    def test_error_on_hidden_page_opens_it(self):
        cfg = new_cfg()
        cfg["pumps"][0]["nozzles"][0]["tank"] = 99                 # пистолет без резервуара
        w = self.make(cfg)
        before = self.path.read_text(encoding="utf-8")
        w.open_page("fuel")
        self.assertFalse(w.save())
        self.assertIs(w.stack.currentWidget(), w.pages["pumps"])
        self.assertIn("не выбран резервуар", w.pages["pumps"].error_label.text())
        self.assertFalse(w.pages["pumps"].error_label.isHidden())
        self.assertEqual(w.tree.currentItem().data(0, 256), "pump:1")
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.backups(), [])

    def test_every_problem_page_opens_its_owner(self):
        cases = [("requisites", "requisites"), ("fuel", "fuel"), ("tanks", "tanks"), ("pump:1", "pumps"),
                 ("line:0", "devices"), ("gauge:0", "devices"), ("payment:наличные", "payments")]
        cfg = new_cfg()
        cfg["levelgauges"] = [{"name": "У1", "type": "math", "tanks": []}]
        w = self.make(cfg, write=False)
        for page_id, owner in cases:
            w.open_page("control")
            w.open_page(page_id)
            self.assertIs(w.stack.currentWidget(), w.pages[owner], page_id)

    def test_error_on_each_page_kind_shown(self):
        edits = {
            "fuel": lambda c: c["fuels"][0].__setitem__("price", "0.00"),
            "tanks": lambda c: c["tanks"][0].__setitem__("fuel", ""),
            "devices": lambda c: c["lines"][0]["pumps"][1]["addresses"].__setitem__("1", 1),
            "payments": lambda c: [p.pop("default", None) for p in c["payments"].values()],
            "requisites": lambda c: c.__setitem__("legal_entities", [{"code": 1, "name": "А", "inn": ""},
                                                                      {"code": 1, "name": "Б", "inn": ""}]),
        }
        for owner, edit in edits.items():
            cfg = new_cfg()
            edit(cfg)
            w = self.make(cfg, write=False)
            w.open_page("control")
            self.assertFalse(w.save(), owner)
            self.assertIs(w.stack.currentWidget(), w.pages[owner], owner)
            self.assertFalse(w.pages[owner].error_label.isHidden(), owner)

    def test_save_trims_text_fields(self):
        cfg = new_cfg()
        cfg["station"] = "  АЗС 7 "
        cfg["lines"][0]["name"] = " Север  "
        w = self.make(cfg)
        self.assertTrue(w.save())
        out = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((out["station"], out["lines"][0]["name"]), ("АЗС 7", "Север"))

    def test_save_writes_backup_and_new_format(self):
        raw = user_like_config()
        old_text = json.dumps(raw, ensure_ascii=False, indent=2)
        self.path.write_text(old_text, encoding="utf-8")
        w = self.make(raw, write=False)
        w.ask_warnings = lambda warns: True
        self.assertTrue(w.save())
        bak = self.backups()
        self.assertEqual(len(bak), 1)
        self.assertEqual(bak[0].read_text(encoding="utf-8"), old_text)
        out = json.loads(self.path.read_text(encoding="utf-8"))
        for key in ("fuels", "tanks", "pumps"):
            self.assertIn(key, out)
        self.assertNotIn("nozzles", out["lines"][0])
        self.assertEqual(w.result(), 1)

    def test_warning_pump_without_line_can_save(self):
        cfg = new_cfg()
        cfg["lines"][0]["pumps"] = cfg["lines"][0]["pumps"][:1]
        cfg["lines"][1]["pumps"] = []
        w = self.make(cfg)
        asked = []
        w.ask_warnings = lambda warns: asked.append(warns) or True
        self.assertTrue(w.save())
        self.assertTrue(any("не назначена" in x for x in asked[0]), asked)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["pumps"], cfg["pumps"])

    def test_warning_declined_writes_nothing(self):
        cfg = new_cfg()
        cfg["lines"][0]["pumps"] = cfg["lines"][0]["pumps"][:1]
        cfg["lines"][1]["pumps"] = []
        w = self.make(cfg)
        before = self.path.read_text(encoding="utf-8")
        w.ask_warnings = lambda warns: False
        self.assertFalse(w.save())
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.backups(), [])

    def test_empty_station_name_blocks_save(self):
        cfg = new_cfg()
        cfg["station"] = "  "
        w = self.make(cfg)
        before = self.path.read_text(encoding="utf-8")
        self.assertFalse(w.save())
        self.assertIs(w.stack.currentWidget(), w.pages["requisites"])
        self.assertIn("Укажите название АЗС", w.pages["requisites"].error_label.text())
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_failed_write_is_reported_and_leaves_file_intact(self):
        w = self.make(new_cfg())
        before = self.path.read_text(encoding="utf-8")
        with mock.patch("azsfront.ui.settings.window.os.replace", side_effect=OSError("диск занят")),                 mock.patch.object(QMessageBox, "critical") as crit:
            self.assertFalse(w.save())
        crit.assert_called_once()
        shown = " ".join(str(a) for a in crit.call_args.args)
        self.assertIn(str(self.path), shown)
        self.assertIn("диск занят", shown)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(list(Path(self.tmp.name).glob("*.tmp")), [])
        self.assertNotEqual(w.result(), 1)

    def test_write_goes_through_tmp_file(self):
        w = self.make(new_cfg())
        with mock.patch("azsfront.ui.settings.window.os.replace", wraps=os.replace) as rep:
            self.assertTrue(w.save())
        src, dst = rep.call_args.args
        self.assertEqual((Path(src).name, Path(dst)), ("config.json.tmp", self.path))
        self.assertFalse(Path(src).exists())

    def test_default_ask_warnings_uses_messagebox(self):
        w = self.make(new_cfg(), write=False)
        with mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Yes) as m:
            self.assertTrue(w.ask_warnings(["а", "б"]))
        self.assertIn("Всё равно сохранить?", m.call_args.args[2])
        with mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.No):
            self.assertFalse(w.ask_warnings(["а"]))

    def test_save_without_existing_file_makes_no_backup(self):
        w = self.make(new_cfg(), write=False)
        self.assertTrue(w.save())
        self.assertTrue(self.path.exists())
        self.assertEqual(self.backups(), [])

    def test_direct_start_off_reaches_driver(self):
        cfg = new_cfg()
        cfg["lines"][0]["direct_start"] = False
        w = self.make(cfg)
        self.assertTrue(w.save())
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertFalse(saved["lines"][0]["direct_start"])
        st = Station(runtime(saved), _journal())
        for line in st.lines:
            line.open()
        nz = st.find(1, 1)
        nz.line.emulator.lift(nz.addr)
        st.poll_once()
        st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        self.assertNotIn("V", nz.line.emulator.nozzles[nz.addr].log)


class MenuTests(unittest.TestCase):
    def _menu(self, tmp):
        cfg, warns = migrate(new_cfg())
        st = Station(runtime(cfg), _journal())
        menu = MainMenu(st, cfg, st.journal, Path(tmp) / "config.json", warnings=warns)
        self.addCleanup(menu.gauges.stop)
        self.addCleanup(menu.close)
        return menu

    def test_mainmenu_opens_settings_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            menu = self._menu(tmp)
            made = []

            class Fake:
                def __init__(self, parent, config, path, warnings=None, shift_open=False, applied_fuels=None, **kw):
                    made.append((parent, config, path, warnings))
                    self.cfg = config

                def exec(self):
                    return 1

            old = menu.station
            with mock.patch.object(mainmenu, "SettingsWindow", Fake), \
                    mock.patch.object(QMessageBox, "information") as info:
                menu.open_settings()
            self.assertEqual(len(made), 1)
            self.assertIs(made[0][1], menu.config)                   # сырой конфиг, а не runtime
            self.assertNotIn("nozzles", made[0][1]["lines"][0])
            self.assertEqual(made[0][2], Path(tmp) / "config.json")
            self.assertEqual(made[0][3], [])                         # new_cfg() уже в новом формате
            info.assert_not_called()                                 # без «после перезапуска программы»
            self.assertIsNot(menu.station, old)                      # применено сразу, станция по runtime
            self.assertEqual(sorted(menu.station.pumps()), sorted(old.pumps()))
            self.assertEqual(menu.warnings, [])                      # файл переписан в новом формате

    def test_mainmenu_cancel_shows_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            menu = self._menu(tmp)

            class Fake:
                def __init__(self, *a, **kw):
                    pass

                def exec(self):
                    return 0

            with mock.patch.object(mainmenu, "SettingsWindow", Fake), \
                    mock.patch.object(QMessageBox, "information") as info:
                menu.open_settings()
            info.assert_not_called()

    def _capturing_exec(self, captured, after=None):
        def fake(win):
            captured.append(win)
            return after(win) if after else 0
        return mock.patch.object(SettingsWindow, "exec", autospec=True, side_effect=fake)

    def test_startup_migrate_warnings_reach_settings_window(self):
        # как в main(): файл старый, MainMenu получает уже переведённый конфиг и предупреждения
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(user_like_config(), ensure_ascii=False), encoding="utf-8")
            cfg, warns = migrate(json.loads(path.read_text(encoding="utf-8")))
            st = Station(runtime(cfg), _journal())
            menu = MainMenu(st, cfg, st.journal, path, warnings=warns)
            self.addCleanup(menu.gauges.stop)
            self.addCleanup(menu.close)
            seen = []
            with self._capturing_exec(seen):
                menu.open_settings()
            w = seen[0]
            self.assertFalse(w.warning_label.isHidden())
            self.assertIn("разные цены", w.warning_label.text())
            seen[0].deleteLater()

    def test_reopen_settings_shows_saved_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            menu = self._menu(tmp)
            seen = []

            def first(win):
                win.cfg["station"] = "ПЕРВОЕ"
                self.assertTrue(win.save())
                return 1

            with self._capturing_exec(seen, first), mock.patch.object(QMessageBox, "information"):
                menu.open_settings()
            with self._capturing_exec(seen):
                menu.open_settings()
            self.assertEqual(seen[1].cfg["station"], "ПЕРВОЕ")
            for w in seen:
                w.deleteLater()

    def test_old_dialog_is_gone(self):
        self.assertFalse((Path(__file__).resolve().parents[1] / "azsfront" / "settings_dialog.py").exists())


if __name__ == "__main__":
    unittest.main()
