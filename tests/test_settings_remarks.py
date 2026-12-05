"""Замечания по «Параметрам системы» (04.11.2026): целые числа резервуаров, флажки, правка с первого щелчка,
ширина колонок, «Сохранить» без выхода, параметры протокола по протоколу, связь устройств,
порт кассы списком, проверка связи и поиск кассы, дополнительные параметры драйвера Штрих."""

import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget  # noqa: E402

from fake_drvfr import FakeDrvFR  # noqa: E402
from azsfront import devstatus  # noqa: E402
from azsfront.kassa import probe  # noqa: E402
from azsfront.kassa.model import KassaError, KassaStatus  # noqa: E402
from azsfront.kassa.poscenter import BAUD_CODES, PoscenterKassa  # noqa: E402
from azsfront.protocols.common import LineSettings, NozzleStatus, State  # noqa: E402
from azsfront.protocols.iskra import Iskra  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.settings.common import ComPortBox, FIRST_CLICK_EDIT  # noqa: E402
from azsfront.ui.settings.pages_devices import ProtocolDialog  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from test_stationcfg import new_cfg  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
ENTITY = {"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}


class WindowCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.wins = []

    def tearDown(self):
        for w in self.wins:
            w.ask_discard = lambda: True
            w.close()
            w.deleteLater()
        self.tmp.cleanup()

    def make(self, cfg, **kw):
        w = SettingsWindow(None, cfg, self.path, **kw)
        self.wins.append(w)
        return w


# 1. целые числа резервуаров
class TanksWholeTest(WindowCase):
    def test_tank_numbers_shown_and_kept_whole(self):
        cfg = new_cfg()
        cfg["tanks"][0].update(capacity="11732,000", height_mm=2190.0, dead_l=10.6, volume=500.4)
        w = self.make(cfg)
        w.open_page("tanks")
        page = w.pages["tanks"]
        t = page.table
        self.assertEqual(t.item(0, page.COL_CAPACITY).text(), "11732")
        self.assertEqual(t.item(0, page.COL_HEIGHT).text(), "2190")
        self.assertEqual(t.item(0, page.COL_DEAD_L).text(), "11")
        self.assertEqual(t.item(0, page.COL_VOLUME).text(), "500")
        t.item(0, page.COL_CAPACITY).setText("12000,7")
        self.assertEqual(w.cfg["tanks"][0]["capacity"], 12001)
        t.item(0, page.COL_PIPE).setText("3.2")
        self.assertEqual(w.cfg["tanks"][0]["pipe_l"], 3)


# 2. флажки, 3. первый щелчок, 7. ширина колонок
class LookTest(WindowCase):
    def test_checkbox_indicator_is_styled(self):
        qss = theme.build_qss("light")
        self.assertIn("QCheckBox::indicator", qss)
        self.assertIn("QAbstractItemView::indicator:checked", qss)
        icon = theme.check_icon("#ffffff")
        self.assertTrue(Path(icon).is_file())
        self.assertIn("<svg", Path(icon).read_text(encoding="utf-8"))

    def test_tables_edit_on_first_click_and_fit_columns(self):
        w = self.make(new_cfg())
        tables = w.findChildren(QTableWidget)
        self.assertTrue(tables)
        for t in tables:
            with self.subTest(table=t.parent().objectName() or t.horizontalHeaderItem(0).text()):
                if t.editTriggers() != QAbstractItemView.NoEditTriggers:
                    self.assertEqual(t.editTriggers(), FIRST_CLICK_EDIT)
                header = t.horizontalHeader()
                self.assertTrue(header.stretchLastSection())
                self.assertEqual(header.sectionResizeMode(0), QHeaderView.ResizeToContents)

    def test_fuel_description_not_stretched(self):
        w = self.make(new_cfg())
        page = w.pages["fuel"]
        self.assertNotEqual(page.table.horizontalHeader().sectionResizeMode(page.COL_DESC), QHeaderView.Stretch)


# 6. «Сохранить» не выкидывает из окна
class SaveStaysTest(WindowCase):
    def test_save_applies_and_window_stays(self):
        applied = []
        w = self.make(new_cfg(), on_saved=applied.append)
        w.cfg["station"] = "АЗС 7"
        self.assertTrue(w.save())
        self.assertEqual(applied[0]["station"], "АЗС 7")
        self.assertIsNot(applied[0], w.cfg)                     # дальнейшие правки не трогают применённое
        self.assertEqual(w.result(), 0)                         # окно не закрыто
        self.assertTrue(w.saved_live)
        self.assertIn("сохранены", w.status_label.text())
        self.assertEqual(w.close_button.text(), "Закрыть")
        self.assertFalse(w.unsaved())
        w.reject()
        self.assertEqual(w.result(), SettingsWindow.Accepted)  # было сохранение — для меню «принято»

    def test_close_with_unsaved_asks(self):
        w = self.make(new_cfg(), on_saved=lambda cfg: None)
        w.cfg["station"] = "АЗС 8"
        asked = []
        w.ask_discard = lambda: asked.append(1) or False
        w.reject()
        self.assertEqual(asked, [1])
        self.assertTrue(w.isVisible() or w.result() == 0)       # «Нет» — окно остаётся
        w.ask_discard = lambda: True
        w.reject()
        self.assertEqual(w.result(), SettingsWindow.Rejected)

    def test_without_callback_old_behaviour(self):
        w = self.make(new_cfg())
        self.assertEqual(w.close_button.text(), "Отмена")
        self.assertTrue(w.save())
        self.assertEqual(w.result(), SettingsWindow.Accepted)


# 4. параметры протокола — у каждого свои
class ProtocolDialogTest(unittest.TestCase):
    def visible(self, dlg, widget) -> bool:
        return dlg.form.isRowVisible(widget)

    def test_only_own_rows_visible(self):
        dlg = ProtocolDialog(None, {"protocol": "iskra"})
        self.assertIn("Искра", dlg.windowTitle())
        for w in (dlg.vol_mode, dlg.link_flag, dlg.div_volume, dlg.div_price, dlg.div_money, dlg.div_counter):
            self.assertTrue(self.visible(dlg, w))
        for w in (dlg.price_fmt, dlg.direct_start, dlg.topup_mode, dlg.pde_price, dlg.pde_codes):
            self.assertFalse(self.visible(dlg, w))
        dlg = ProtocolDialog(None, {"protocol": "topaz20"})
        self.assertTrue(self.visible(dlg, dlg.price_fmt))
        self.assertFalse(self.visible(dlg, dlg.div_volume))

    def test_iskra_apply_writes_dividers(self):
        line = {"protocol": "iskra"}
        dlg = ProtocolDialog(None, line)
        self.assertEqual((dlg.div_volume.currentText(), dlg.div_price.currentText(), dlg.div_money.currentText()),
                         ("1000", "100", "100"))
        dlg.div_volume.setCurrentIndex(dlg.div_volume.findData(2))
        dlg.div_counter.setCurrentIndex(dlg.div_counter.findData(2))
        dlg.link_flag.setChecked(False)
        dlg.apply()
        self.assertEqual((line["iskra_volume_decimals"], line["iskra_price_decimals"], line["iskra_money_decimals"],
                          line["iskra_counter_decimals"], line["iskra_link_flag"]), (2, 2, 2, 2, False))
        dlg = ProtocolDialog(None, line)
        dlg.div_counter.setCurrentIndex(dlg.div_counter.findData(None))
        dlg.apply()
        self.assertNotIn("iskra_counter_decimals", line)


class IskraOptionsTest(unittest.TestCase):
    def driver(self, **extra):
        return Iskra(mock.Mock(), LineSettings(port="COM1", protocol="iskra", extra=extra))

    def test_counter_decimals(self):
        self.assertEqual(self.driver().counter_dec, 2)                       # объём 3.3 → счётчики 6.2
        self.assertEqual(self.driver(iskra_volume_decimals=2).counter_dec, 2)
        self.assertEqual(self.driver(iskra_counter_decimals=3).counter_dec, 3)

    def test_link_flag(self):
        self.assertTrue(self.driver().link_flag)
        self.assertFalse(self.driver(iskra_link_flag=False).link_flag)


# 5, 10. состояние порта и колонка «Связь»
def fake_line(name="Искра", port="COM1", connected=True, error="", states=(State.IDLE,)):
    nozzles = [SimpleNamespace(pump=i + 1, status=NozzleStatus(st)) for i, st in enumerate(states)]
    return SimpleNamespace(name=name, s=SimpleNamespace(port=port), connected=connected, error=error, nozzles=nozzles)


class DevStatusTest(unittest.TestCase):
    def test_port_problem_texts(self):
        busy = "could not open port 'COM1': PermissionError(13, 'Отказано в доступе.', None, 5)"
        missing = "could not open port 'COM9': FileNotFoundError(2, 'Не удается найти указанный файл.', None, 2)"
        self.assertIn("занят другой программой", devstatus.port_problem(busy, "COM1"))
        self.assertIn("нет порта COM9", devstatus.port_problem(missing, "COM9"))
        self.assertIn("недоступен", devstatus.port_problem("что-то ещё", "COM2"))

    def test_line_link(self):
        self.assertEqual(devstatus.line_link(fake_line()).level, devstatus.OK)
        busy = fake_line(connected=False, error="PermissionError(13, 'Отказано в доступе.')")
        self.assertEqual(devstatus.line_link(busy).level, devstatus.BAD)
        self.assertIn("занят", devstatus.line_link(busy).text)
        silent = fake_line(states=(State.OFFLINE, State.OFFLINE))
        self.assertIn("колонки не отвечают", devstatus.line_link(silent).text)
        part = fake_line(states=(State.IDLE, State.OFFLINE))
        self.assertEqual(devstatus.line_link(part), devstatus.Link(devstatus.WARN, "нет ответа: ТРК 2"))

    def test_config_line_link(self):
        found = devstatus.statuses(SimpleNamespace(lines=[fake_line()]))
        self.assertEqual(devstatus.config_line_link(found, {"name": "Искра", "port": "COM1"}, ["COM1"]).level, "ok")
        self.assertIn("нет порта COM7", devstatus.config_line_link(found, {"name": "Искра", "port": "COM7"},
                                                                  ["COM1"]).text)
        self.assertIn("сохраните", devstatus.config_line_link(found, {"name": "Искра", "port": "emulator"}, []).text)

    def test_kassa_link(self):
        svc = SimpleNamespace(kassa=object(), last_status=None, last_error=None)
        self.assertEqual(devstatus.kassa_link(svc).level, devstatus.OFF)
        svc.last_status, svc.last_error = KassaStatus(False), KassaError("offline", "нет ответа")
        self.assertEqual(devstatus.kassa_link(svc).level, devstatus.BAD)
        svc.last_status = KassaStatus(True, model="Посцентр", serial="123")
        self.assertEqual(devstatus.kassa_link(svc), devstatus.Link(devstatus.OK, "связь есть, Посцентр № 123"))

    def test_devices_page_column(self):
        cfg = new_cfg()
        cfg["lines"][0].update(name="Искра", port="COM1")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        busy = fake_line(connected=False, error="PermissionError(13, 'Отказано в доступе.')")
        w = SettingsWindow(None, cfg, Path(tmp.name) / "c.json",
                           device_status=lambda: devstatus.statuses(SimpleNamespace(lines=[busy])))
        self.addCleanup(w.deleteLater)
        page = w.pages["devices"]
        self.assertEqual(page.table.horizontalHeaderItem(page.COL_LINK).text(), "Связь")
        self.assertIn("занят другой программой", page.table.item(0, page.COL_LINK).text())
        w.open_page("line:0")
        page.refresh_links()
        self.assertIn("занят", page.line_page.link_label.text())


# 9. порт кассы — список
class ComPortBoxTest(unittest.TestCase):
    def test_lists_system_ports_and_keeps_value(self):
        box = ComPortBox(ports=lambda: [1, 3, 4])
        got = []
        box.valueChanged.connect(got.append)
        box.setValue(7)
        self.assertEqual(box.value(), 7)
        self.assertEqual([box.itemData(i) for i in range(box.count())], [1, 3, 4, 7])
        self.assertIn("нет в системе", box.itemText(3))
        box.setCurrentIndex(box.findData(3))
        self.assertEqual(box.value(), 3)
        box.setEditText("COM12")
        self.assertEqual(box.value(), 12)
        self.assertEqual(got, [7, 3, 12])


# 8. касса Штрих: проверка связи, поиск, доп. параметры
class SearchDrvFR(FakeDrvFR):
    def __init__(self, port, baud):
        super().__init__()
        self.want = (port, BAUD_CODES[baud])

    def m_Connect(self):
        if (self.props.get("ComNumber"), self.props.get("BaudRate")) != self.want:
            return -1, "Нет связи"
        return None


class PoscenterExtrasTest(unittest.TestCase):
    def test_search_finds_port_and_baud(self):
        fake = SearchDrvFR(4, 57600)
        k = PoscenterKassa({"com_port": 1}, bridge=fake)
        seen = []
        self.assertEqual(k.search([2, 4], progress=seen.append), (4, 57600))
        self.assertIn("COM2, 115200", seen)
        self.assertEqual((k.p["com_port"], k.p["baudrate"]), (4, 57600))
        self.assertIsNone(PoscenterKassa({}, bridge=SearchDrvFR(9, 9600)).search([2]))

    def test_cashier_position_timezone_department_report(self):
        fake = FakeDrvFR(mode=2)
        k = PoscenterKassa({"cashier_position": "оператор", "timezone_auto": True, "timezone": 4,
                            "department_report_before_z": True}, bridge=fake)
        k.open()
        s = fake.set_of("Connect")
        self.assertEqual((s["TimeZoneAutoSetup"], s["TimeZoneAutoSetupValue"]), (True, 4))
        k.close_shift("Иванов И. И.", "")
        self.assertLess(fake.methods().index("PrintDepartmentReport"), fake.methods().index("FNBeginCloseSession"))
        tag = next(v for m, v in fake.calls if m == "FNSendTag" and v.get("TagNumber") == 1021)
        self.assertEqual(tag["TagValueStr"], "оператор Иванов И. И.")

    def test_defaults_off(self):
        fake = FakeDrvFR(mode=2)
        k = PoscenterKassa({}, bridge=fake)
        k.open()
        self.assertNotIn("TimeZoneAutoSetup", fake.set_of("Connect"))
        k.close_shift("Иванов И. И.", "")
        self.assertNotIn("PrintDepartmentReport", fake.methods())


class ProbeTest(unittest.TestCase):
    def test_check_uses_running_service_when_same(self):
        kcfg = {"driver": "poscenter", "poscenter": {"com_port": 3}}
        calls = []

        class Svc:
            def submit(self, name, fn, done):
                calls.append(name)
                done(KassaStatus(True, model="Посцентр", shift_open=True, shift_no=5), None)

        ok, text = probe.check(kcfg, Svc(), dict(kcfg))
        self.assertTrue(ok)
        self.assertIn("смена 5 открыта", text)
        self.assertEqual(calls, ["Проверка связи"])

    def test_check_with_own_driver(self):
        fake = FakeDrvFR(mode=4)
        ok, text = probe.check({"driver": "poscenter"}, factory=lambda k: PoscenterKassa({}, bridge=fake))
        self.assertTrue(ok)
        self.assertIn("смена закрыта", text)
        self.assertTrue(fake.stopped)                           # драйвер закрыт — порт свободен
        fake = FakeDrvFR()
        fake.fail("Connect", -1, "Нет связи")
        ok, text = probe.check({"driver": "poscenter"}, factory=lambda k: PoscenterKassa({}, bridge=fake))
        self.assertFalse(ok)
        self.assertIn("Нет связи", text)

    def test_search_skips_busy_ports(self):
        made = []

        def factory(k):
            made.append(k)
            return PoscenterKassa(k.get("poscenter") or {}, bridge=SearchDrvFR(5, 115200))

        params, text = probe.search({"driver": "poscenter", "poscenter": {"password": 30}}, [1, 5], {1: "линия Искра"},
                                    factory=factory)
        self.assertEqual((params["com_port"], params["baudrate"], params["password"]), (5, 115200, 30))
        self.assertIn("COM1 (линия Искра)", text)
        self.assertEqual(probe.search({"driver": "atol"}, [1])[0], None)


class KassaPageTest(WindowCase):
    def page(self):
        cfg = new_cfg()
        cfg["legal_entities"] = [dict(ENTITY)]
        cfg["kassa"] = {"driver": "poscenter", "legal_entity": 1, "poscenter": {"com_port": 3}}
        w = self.make(cfg)
        w.open_page("cashbox")
        return w, w.pages["cashbox"]

    def test_sno_follows_entity(self):
        w, page = self.page()
        self.assertEqual(page.sno.currentData(), "ОСН")
        page.sno.setCurrentIndex(page.sno.findData("ПСН"))
        self.assertEqual(w.cfg["legal_entities"][0]["tax_system"], "ПСН")

    def test_extra_fields_written(self):
        w, page = self.page()
        page.tz_auto.setChecked(True)
        page.timezone.setCurrentIndex(page.timezone.findData(4))
        page.position.setText("оператор")
        page.position.editingFinished.emit()
        page.dep_report.setChecked(True)
        pc = w.cfg["kassa"]["poscenter"]
        self.assertEqual((pc["timezone_auto"], pc["timezone"], pc["cashier_position"],
                          pc["department_report_before_z"], pc["com_port"]), (True, 4, "оператор", True, 3))

    def test_check_and_search_buttons(self):
        w, page = self.page()
        page.probe_check = lambda k: (True, f"Связь есть, COM{k['poscenter']['com_port']}")
        page.check_button.click()
        page.wait_job()
        self.assertEqual(page.probe_label.text(), "Связь есть, COM3")
        page.probe_search = lambda k, progress: ({**k["poscenter"], "com_port": 6, "baudrate": 57600},
                                                 "Найдена касса: COM6, 57600 бит/с.")
        page.search_button.click()
        page.wait_job()
        self.assertIn("сохраните", page.probe_label.text())
        self.assertEqual((page.com_port.value(), page.baudrate.currentData()), (6, 57600))
        self.assertEqual(w.cfg["kassa"]["poscenter"]["com_port"], 6)


if __name__ == "__main__":
    unittest.main()
