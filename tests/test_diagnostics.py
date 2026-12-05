"""Подготовка к тесту на АЗС: подробный журнал обмена, сборка журнала для отправки, резервные копии,
пометка кассы-эмулятора."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws_helpers import close_ws  # noqa: E402
from azsfront import backup, diag, exchlog  # noqa: E402
from azsfront.bases import diag_settings  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.kassa.combridge import DEFAULT_POWERSHELL, ComBridge  # noqa: E402
from azsfront.kassa.emul import EMUL_INDICATOR, EmulKassa  # noqa: E402
from azsfront.kassa.service import KassaService  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.settings.pages_general import ControlPage  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
SLOW = str(Path(__file__).resolve().parent / "data" / "slow_bridge.ps1")


def text_of(folder: Path) -> str:
    return (Path(folder) / exchlog.LOG_NAME).read_text(encoding="utf-8")


class ExchLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(exchlog.configure, None)

    def test_off_by_default_writes_nothing(self):
        exchlog.log("ТРК", "что-то")
        exchlog.log_frame("Линия 1", "->", b"\x01")
        self.assertIsNone(exchlog.current())
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_frame_and_text_with_time(self):
        exchlog.configure(self.tmp.name)
        exchlog.log_frame("Линия 1 — Искра", "->", bytes([0x01, 0xAB, 0x17]))
        exchlog.log("КАССА", "команда")
        exchlog.configure(None)
        lines = text_of(self.tmp.name).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} ТРК\s+Линия 1 — Искра: -> 01 AB 17$")
        self.assertIn("КАССА", lines[1])

    def test_mask_hides_secrets_only(self):
        data = {"Password": 30, "kassa": {"poscenter": {"password": "30", "com_port": 7}, "api_token": "abc"},
                "list": [{"pin_key": "1"}], "name": "Иванов", "empty_password": ""}
        out = exchlog.mask(data)
        self.assertEqual(out["Password"], "***")
        self.assertEqual(out["kassa"]["poscenter"], {"password": "***", "com_port": 7})
        self.assertEqual(out["kassa"]["api_token"], "***")
        self.assertEqual(out["list"], [{"pin_key": "***"}])
        self.assertEqual((out["name"], out["empty_password"]), ("Иванов", ""))
        self.assertEqual(data["Password"], 30)              # исходные данные не тронуты

    def test_rotation_limits_size(self):
        log = exchlog.ExchangeLog(self.tmp.name, max_bytes=2000, backups=2)
        for i in range(200):
            log.write("ТРК", f"строка {i} " + "x" * 50)
        log.close()
        files = sorted(p.name for p in Path(self.tmp.name).iterdir())
        self.assertEqual(files, ["azsfront.log", "azsfront.log.1", "azsfront.log.2"])
        self.assertLess(sum(p.stat().st_size for p in Path(self.tmp.name).iterdir()), 3 * 2200)

    def test_unwritable_folder_means_no_log(self):
        blocker = Path(self.tmp.name) / "файл"
        blocker.write_text("x", encoding="utf-8")
        self.assertIsNone(exchlog.configure(blocker / "logs"))      # папку не создать — программа живёт без журнала
        exchlog.log("ТРК", "не падает")


class StationLogTest(unittest.TestCase):
    def test_line_frames_and_sale_events_logged(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(exchlog.configure, None)
        exchlog.configure(tmp.name)
        cfg = default_config()
        st = Station(cfg, Journal(":memory:"))
        st.start()
        try:
            st.poll_once()
            nz = st.nozzles[0]
            st.preset(nz, PresetKind.VOLUME, Decimal("5"))
        finally:
            st.stop()
        exchlog.configure(None)
        text = text_of(tmp.name)
        self.assertIn(" ТРК ", text)
        self.assertIn("->", text)
        self.assertIn("<-", text)
        self.assertIn("ПРОДАЖА", text)
        self.assertIn(nz.title, text)
        self.assertIn("order:", text)

    def test_station_on_event_still_reaches_the_window(self):
        st = Station(default_config(), Journal(":memory:"))
        got = []
        st.on_event = lambda kind, data: got.append(kind)
        st.on_event("order", st.nozzles[0])
        self.assertEqual(got, ["order"])
        st.on_event = lambda kind, data: None               # как делает stop(): события окну больше не идут
        st.on_event("order", st.nozzles[0])
        self.assertEqual(got, ["order"])


class KassaLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(exchlog.configure, None)
        exchlog.configure(self.tmp.name)

    def test_service_events_with_receipt_numbers(self):
        svc = KassaService(EmulKassa(), status_every=3600)
        svc.start()
        try:
            self.assertTrue(svc.wait_idle())
            svc.submit("open_shift", lambda k: k.open_shift("Иванов", "7400000000"))
            self.assertTrue(svc.wait_idle())
        finally:
            svc.stop()
        exchlog.configure(None)
        text = text_of(self.tmp.name)
        self.assertIn("КАССА", text)
        self.assertIn("open_shift: готово ФД=", text)
        self.assertIn("состояние:", text)

    @unittest.skipUnless(os.path.exists(DEFAULT_POWERSHELL), "нет 32-битного PowerShell")
    def test_bridge_commands_logged_without_password(self):
        b = ComBridge(script=SLOW, timeout=10)
        try:
            b.call("Connect", {"Password": 30, "ComNumber": 6}, ["ResultCode"])
        finally:
            b.stop()
        exchlog.configure(None)
        text = text_of(self.tmp.name)
        self.assertIn('"call": "Connect"', text)
        self.assertIn('"ComNumber": 6', text)
        self.assertIn('"Password": "***"', text)
        self.assertNotIn('"Password": 30', text)
        self.assertIn("<-", text)


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = self.root / "config.json"
        self.cfg.write_text('{"station": "АЗС"}', encoding="utf-8")
        self.db_path = self.root / "journal.sqlite3"
        self.db = sqlite3.connect(self.db_path)
        self.db.execute("CREATE TABLE t (x INTEGER)")
        self.db.execute("INSERT INTO t VALUES (42)")
        self.db.commit()
        self.addCleanup(self.db.close)

    def test_copy_has_database_config_and_reason(self):
        dest = backup.make_backup(self.db, self.cfg, self.root / "backup", reason="запуск программы")
        self.assertEqual(json.loads((dest / "config.json").read_text(encoding="utf-8")), {"station": "АЗС"})
        self.assertIn("запуск программы", (dest / "причина.txt").read_text(encoding="utf-8"))
        copy = sqlite3.connect(dest / "journal.sqlite3")
        try:
            self.assertEqual(copy.execute("SELECT x FROM t").fetchall(), [(42,)])
        finally:
            copy.close()

    def test_keeps_only_last_n(self):
        t0 = datetime(2026, 11, 3, 10, 0, 0)
        for i in range(5):
            backup.make_backup(self.db, self.cfg, self.root / "backup", keep=3, now=t0 + timedelta(minutes=i))
        names = [p.name for p in backup.backups(self.root / "backup")]
        self.assertEqual(names, ["2026-11-03_10-02-00", "2026-11-03_10-03-00", "2026-11-03_10-04-00"])

    def test_two_copies_in_one_second_do_not_overwrite(self):
        t = datetime(2026, 11, 3, 10, 0, 0)
        a = backup.make_backup(self.db, self.cfg, self.root / "backup", now=t)
        b = backup.make_backup(self.db, self.cfg, self.root / "backup", now=t)
        self.assertNotEqual(a, b)
        self.assertEqual(len(backup.backups(self.root / "backup")), 2)

    def test_failed_copy_leaves_no_half_folder(self):
        class Broken:
            def backup(self, target):
                raise sqlite3.OperationalError("disk full")
        with self.assertRaises(sqlite3.OperationalError):
            backup.make_backup(Broken(), self.cfg, self.root / "backup")
        self.assertEqual(backup.backups(self.root / "backup"), [])

    def test_without_database_only_config(self):
        dest = backup.make_backup(None, self.cfg, self.root / "backup")
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["config.json"])


class CollectTest(unittest.TestCase):
    def test_zip_has_logs_masked_config_and_info(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        logs = root / "logs"
        log = exchlog.ExchangeLog(logs, max_bytes=300, backups=2)
        for i in range(20):
            log.write("ТРК", f"кадр {i} " + "ab" * 20)
        log.close()
        cfg = {"station": "АЗС Тест", "kassa": {"driver": "poscenter", "poscenter": {"password": "30", "com_port": 7}},
               "lines": [{"name": "Линия 1", "protocol": "iskra", "port": "COM3"}]}
        out = diag.collect(cfg, logs, root / "out" / "журнал.zip")
        with zipfile.ZipFile(out) as z:
            names = set(z.namelist())
            self.assertTrue({"о_программе.txt", "config.json", "logs/azsfront.log"} <= names)
            self.assertTrue(any(n.startswith("logs/azsfront.log.") for n in names))
            saved = json.loads(z.read("config.json").decode("utf-8"))
            info = z.read("о_программе.txt").decode("utf-8")
        self.assertEqual(saved["kassa"]["poscenter"], {"password": "***", "com_port": 7})
        self.assertIn("Драйвер кассы: poscenter", info)
        self.assertIn("Линия 1 — iskra COM3", info)
        self.assertEqual(cfg["kassa"]["poscenter"]["password"], "30")      # исходный конфиг не тронут

    def test_no_logs_still_makes_zip(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = diag.collect({"station": "А"}, Path(tmp.name) / "нет", Path(tmp.name) / "a.zip")
        with zipfile.ZipFile(out) as z:
            self.assertEqual(sorted(z.namelist()), ["config.json", "о_программе.txt"])


class DiagSettingsTest(unittest.TestCase):
    def test_defaults_and_bad_values(self):
        self.assertEqual(diag_settings({}), {"exchange_log": False, "backup": False, "backup_keep": 10})
        got = diag_settings({"diagnostics": {"exchange_log": True, "backup_keep": "abc"}})
        self.assertEqual((got["exchange_log"], got["backup_keep"]), (True, 10))
        self.assertEqual(diag_settings({"diagnostics": {"backup_keep": 0}})["backup_keep"], 1)
        self.assertEqual(diag_settings({"diagnostics": {"backup_keep": 9999}})["backup_keep"], 100)


class MenuTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = migrate(default_config())[0]
        self.cfg["diagnostics"] = {"exchange_log": True, "backup": True, "backup_keep": 2}
        (self.root / "config.json").write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
        self.journal = Journal(self.root / "journal.sqlite3")
        self.menu = MainMenu(Station(self.cfg, self.journal), self.cfg, self.journal, self.root / "config.json")
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.menu.close()
        exchlog.configure(None)
        self.journal.db.close()
        self.tmp.cleanup()

    def test_start_makes_backup_and_log(self):
        copies = backup.backups(self.root / "backup")
        self.assertEqual(len(copies), 1)
        self.assertTrue((copies[0] / "journal.sqlite3").is_file() and (copies[0] / "config.json").is_file())
        self.assertIn("запуск программы", (copies[0] / "причина.txt").read_text(encoding="utf-8"))
        self.assertTrue((self.root / "logs" / exchlog.LOG_NAME).is_file())

    def test_backup_now_respects_keep(self):
        for reason in ("по кнопке", "закрытие смены"):
            self.assertIsNotNone(self.menu.backup_now(reason))
        self.assertEqual(len(backup.backups(self.root / "backup")), 2)       # хранить 2: запуск ушёл

    def test_apply_diagnostics_switches_log(self):
        self.menu.apply_diagnostics({"diagnostics": {"exchange_log": False}})
        self.assertIsNone(exchlog.current())
        self.menu.apply_diagnostics(self.cfg)
        self.assertIsNotNone(exchlog.current())

    def test_collect_log_from_menu(self):
        out = self.menu.collect_log(self.root / "журнал.zip")
        with zipfile.ZipFile(out) as z:
            self.assertIn("logs/azsfront.log", z.namelist())

    def test_no_backup_when_disabled(self):
        self.menu.config["diagnostics"] = {"backup": False}
        before = len(backup.backups(self.root / "backup"))
        m2 = MainMenu(Station(self.cfg, self.journal), {**self.cfg, "diagnostics": {"backup": False}},
                      self.journal, self.root / "config.json")
        self.addCleanup(m2.close)
        self.assertEqual(len(backup.backups(self.root / "backup")), before)


class ControlPageTest(unittest.TestCase):
    def setUp(self):
        self.page = ControlPage()
        self.cfg = migrate(default_config())[0]
        self.page.load(self.cfg)
        self.addCleanup(self.page.deleteLater)
        self.shown = []
        self.page.inform = lambda parent, title, text: self.shown.append((title, text))

    def test_fields_load_and_write_back(self):
        self.assertFalse(self.page.exchange_log.isChecked())
        self.page.exchange_log.setChecked(True)
        self.page.backup_auto.setChecked(True)
        self.page.backup_keep.setValue(7)
        self.assertEqual(self.cfg["diagnostics"], {"exchange_log": True, "backup": True, "backup_keep": 7})
        again = ControlPage()
        again.load(self.cfg)
        self.addCleanup(again.deleteLater)
        self.assertEqual((again.exchange_log.isChecked(), again.backup_keep.value()), (True, 7))

    def test_buttons_without_menu_explain_themselves(self):
        self.page.btn_collect.click()
        self.page.btn_backup.click()
        self.assertEqual(len(self.shown), 2)
        self.assertIn("главного меню", self.shown[0][1])


class MenuButtonsTest(unittest.TestCase):
    """Кнопки страницы «Управление» в окне настроек, открытом из главного меню."""

    def test_collect_and_backup_buttons(self):
        from azsfront.ui.settings.window import SettingsWindow
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(exchlog.configure, None)
        root = Path(tmp.name)
        cfg = migrate(default_config())[0]
        cfg["diagnostics"] = {"exchange_log": True, "backup_keep": 3}
        journal = Journal(root / "journal.sqlite3")
        self.addCleanup(journal.db.close)
        menu = MainMenu(Station(cfg, journal), cfg, journal, root / "config.json")
        self.addCleanup(menu.close)
        win = SettingsWindow(menu, cfg, root / "config.json")
        self.addCleanup(win.deleteLater)
        page = win.pages["control"]
        shown = []
        page.inform = lambda parent, title, text: shown.append(text)
        zip_path = root / "для отправки.zip"
        original = ControlPage.__dict__["save_file"]
        ControlPage.save_file = staticmethod(lambda parent, start: str(zip_path))
        self.addCleanup(setattr, ControlPage, "save_file", original)
        page.btn_collect.click()
        self.assertTrue(zip_path.is_file())
        self.assertIn(str(zip_path), shown[-1])
        page.btn_backup.click()
        self.assertEqual(len(backup.backups(root / "backup")), 1)
        self.assertIn("Копия сохранена", shown[-1])


class EmulatorMarkTest(unittest.TestCase):
    def test_workstation_marks_emulator_cashbox(self):
        cfg = runtime(migrate(default_config())[0])
        journal = Journal(":memory:")
        svc = KassaService(EmulKassa(), status_every=3600)
        w = Workstation(Station(cfg, journal), cfg, journal, kassa=svc)
        self.addCleanup(close_ws, w)
        self.addCleanup(svc.stop)
        svc.start()
        self.assertEqual(w.status.indicator_text("kkt"), EMUL_INDICATOR)
        self.assertTrue(w.board.has("kassa:emul"))
        msgs = w.board.active(w.clock())
        self.assertTrue(any(m.level == Level.YELLOW and "не фискальные" in m.text for m in msgs))     # жёлтое, не красное
        self.assertFalse(any(m.level == Level.RED for m in msgs))

    def test_real_driver_not_marked(self):
        class Fake(EmulKassa):
            pass
        cfg = runtime(migrate(default_config())[0])
        journal = Journal(":memory:")

        class NotEmul:
            def __init__(self):
                self.kassa = object()
                self.on_event = lambda kind, data: None
            def refresh(self): ...
            def stop(self): return True
        w = Workstation(Station(cfg, journal), cfg, journal, kassa=NotEmul())
        self.addCleanup(close_ws, w)
        self.assertEqual(w.status.indicator_text("kkt"), "Касса")
        self.assertFalse(w.board.has("kassa:emul"))


if __name__ == "__main__":
    unittest.main()
