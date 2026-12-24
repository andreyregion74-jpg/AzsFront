"""Настройки купюроприёмника: проверки, страница, обзор устройств, состояние связи."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from azsfront import devstatus  # noqa: E402
from azsfront.cashin.base import DEFAULTS  # noqa: E402
from azsfront.stationcfg import CASHIN_PAGE, check, migrate  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from tests.cashin_helpers import Rig  # noqa: E402
from tests.qt_app import qapp  # noqa: E402
from tests.test_stationcfg import new_cfg  # noqa: E402

app = qapp()


def cfg(**kw) -> dict:
    c = new_cfg()
    c["cash_acceptor"] = {"driver": "ccnet", "port": "COM77", **kw}
    return c


def problems(c) -> list[str]:
    return [p.field for p in check(c)[0] if p.page == CASHIN_PAGE]


class CheckTest(unittest.TestCase):
    def test_ok_and_absent(self):
        self.assertEqual(problems(cfg()), [])
        self.assertEqual(problems(new_cfg()), [])
        self.assertEqual(problems(cfg(driver="", port="")), [])     # приёмник удалён — его поля не проверяются

    def test_errors(self):
        for kw, field in (({"port": ""}, "port"), ({"port": "tcp://127.0.0.1"}, "port"), ({"driver": "xyz"}, "driver"),
                          ({"baudrate": 4800}, "baudrate"), ({"denominations": []}, "denominations"),
                          ({"denominations": None}, "denominations"), ({"max_amount": 40}, "max_amount"),
                          ({"max_amount": None}, "max_amount"), ({"cassette_capacity": 0}, "cassette_capacity"),
                          ({"cassette_warn": 1001}, "cassette_warn")):
            with self.subTest(kw):
                self.assertEqual(problems(cfg(**kw)), [field])

    def test_port_taken(self):
        c = cfg()
        c["lines"][0]["port"] = "COM77"
        self.assertEqual(problems(c), ["port"])
        c = cfg()
        c["kassa"] = {"driver": "poscenter", "poscenter": {"connection": "com", "com_port": 77}}
        self.assertEqual(problems(c), ["port"])

    def test_migrate_keeps_section(self):
        self.assertEqual(migrate(cfg(max_amount=3000))[0]["cash_acceptor"]["max_amount"], 3000)


class PageTest(unittest.TestCase):
    def window(self, config, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        w = SettingsWindow(None, config, Path(tmp.name) / "config.json", **kw)
        self.addCleanup(w.deleteLater)
        return w

    def test_add_edit_delete(self):
        w = self.window(new_cfg())
        dev, page = w.pages["devices"], w.pages[CASHIN_PAGE]
        self.assertIsNone(w._find_item(CASHIN_PAGE))
        dev.add_cashin_button.click()
        self.assertEqual({k: w.cfg["cash_acceptor"][k] for k in DEFAULTS}, DEFAULTS)
        self.assertFalse(dev.add_cashin_button.isEnabled())
        w.open_page(CASHIN_PAGE)
        self.assertIs(w.stack.currentWidget(), page)
        page.port.setEditText("emulator")
        page.boxes[5000].setChecked(False)
        page.max_amount.setValue(3000)
        c = w.cfg["cash_acceptor"]
        self.assertEqual((c["port"], c["max_amount"], c["denominations"]),
                         ("emulator", 3000, [50, 100, 200, 500, 1000, 2000]))
        self.assertNotIn(5000, c["denominations"])
        self.assertIn(5000, DEFAULTS["denominations"])              # общие умолчания не испорчены
        dev.ask_delete = lambda text: True
        dev.table.selectRow(len(dev._rows) - 1)
        dev._delete()
        self.assertEqual((w.cfg["cash_acceptor"]["driver"], w.cfg["cash_acceptor"]["port"]), ("", "emulator"))
        self.assertIsNone(w._find_item(CASHIN_PAGE))

    def test_delete_line_still_works(self):
        w = self.window(cfg())
        dev = w.pages["devices"]
        n = len(w.cfg["lines"])
        dev.ask_delete = lambda text: True
        dev.table.selectRow(0)
        dev._delete()
        self.assertEqual(len(w.cfg["lines"]), n - 1)
        self.assertEqual(w.cfg["cash_acceptor"]["driver"], "ccnet")

    def test_open_does_not_change_config(self):
        w = self.window(cfg())
        w.open_page(CASHIN_PAGE)
        self.assertFalse(w.unsaved())

    def test_check_button(self):
        w = self.window(cfg(), cashin_check=lambda: "Сначала сохраните")
        w.pages[CASHIN_PAGE].check_button.click()
        self.assertEqual(w.pages[CASHIN_PAGE].check_note.text(), "Сначала сохраните")


class LinkTest(unittest.TestCase):
    def test_link(self):
        self.assertEqual(devstatus.cashin_link(None).level, devstatus.OFF)
        r = Rig()
        self.assertEqual(devstatus.cashin_link(r.svc).level, devstatus.OFF)
        r.ready()
        self.assertEqual(devstatus.cashin_link(r.svc).level, devstatus.OK)
        r.svc.emulator = r.emu
        self.assertIn("ЭМУЛЯТОР", devstatus.cashin_link(r.svc).text)
        r.emu.command("jam")
        r.run()
        self.assertEqual(devstatus.cashin_link(r.svc).level, devstatus.WARN)
        r.emu.command("cut")
        r.run(5)
        self.assertEqual(devstatus.cashin_link(r.svc).level, devstatus.BAD)

    def test_old_firmware(self):
        r = Rig({"denominations": [100, 300]}).ready()
        link = devstatus.cashin_link(r.svc)
        self.assertEqual(link.level, devstatus.WARN)
        self.assertIn("300 ₽", link.text)


if __name__ == "__main__":
    unittest.main()
