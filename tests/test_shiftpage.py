"""Окно «Смена» главного меню: открытие и закрытие смены, сменный отчёт; окно «Движение наличных»."""

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from test_workstation_kassa import kassa_config  # noqa: E402
from azsfront.controller import Journal, Order, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.shift.model import CashMovement  # noqa: E402
from azsfront.shift.service import ShiftService  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui.cashdialog import CashDialog  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.reportspage import ReportsPage  # noqa: E402
from azsfront.ui.shiftpage import ShiftPage  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


def bg_now(page, step, fn):
    """Фоновый шаг окна «Смена» в тесте — сразу, без потока: под нагрузкой полного прогона поток не успевал за тайм-аут.
    Ответ, как у потока, приходит через очередь событий: сразу после нажатия окно ещё «занято»."""
    res, err = None, None
    try:
        res = fn()
    except Exception as e:  # noqa: BLE001 — как в ShiftPage._bg
        err = e
    QTimer.singleShot(0, lambda: page.bg_done.emit(step, res, err))


def wait(cond, timeout=30.0):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("не дождались")
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


class Base(unittest.TestCase):
    with_kassa = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Journal(":memory:")
        self.cfg = kassa_config() if self.with_kassa else migrate(default_config())[0]
        self.cfg["shift"] = {"reports_dir": str(Path(self.tmp.name) / "reports")}
        self.st = Station(runtime(self.cfg), self.journal)
        for line in self.st.lines:                  # опрос без потока: счётчики читаются с имитаторов
            line.open()
        self.st.poll_once()
        self.menu = MainMenu(self.st, self.cfg, self.journal, Path(self.tmp.name) / "config.json")
        self.addCleanup(self.menu.gauges.stop)
        if self.menu.kassa is not None:
            self.assertTrue(self.menu.kassa.wait_idle())
        self.infos: list[str] = []
        self.z_answer = "yes"
        self.cash_calls = 0
        self.saved = {}
        orig = {n: ShiftPage.__dict__[n] for n in ("ask_open_legacy", "ask_z", "edit_cash", "info", "_bg")}
        self.addCleanup(lambda: [setattr(ShiftPage, n, f) for n, f in orig.items()])
        orig_save = ReportsPage.__dict__["ask_save"]
        self.addCleanup(lambda: setattr(ReportsPage, "ask_save", orig_save))
        ReportsPage.ask_save = staticmethod(lambda parent, path, filt: None)
        ShiftPage.ask_open_legacy = staticmethod(lambda parent, by, inn: ("Иванов И. И.", "740000000000"))
        ShiftPage.ask_z = staticmethod(lambda parent: self.z_answer)
        ShiftPage.info = staticmethod(lambda parent, text: self.infos.append(text))
        ShiftPage.edit_cash = staticmethod(self.fake_cash)
        ShiftPage._bg = bg_now
        self.menu.open_shift_page()
        self.page = self.menu.shift_page

    def fake_cash(self, parent, service, config, journal):
        self.cash_calls += 1
        shift = service.current()
        service.sj.save_cash(shift.id, CashMovement(to_office=D("0"), saved_at="2026-10-21T20:00:00"))
        return True

    def tearDown(self):
        for nz in self.menu.station.nozzles:
            nz.order = None
        self.menu.close()
        self.menu.deleteLater()
        app.processEvents()
        self.journal.close()
        self.tmp.cleanup()

    def settle(self):
        wait(lambda: not self.page.busy)
        if self.menu.kassa is not None:
            self.assertTrue(self.menu.kassa.wait_idle())
        app.processEvents()

    def open_shift(self):
        self.page.btn_open.click()
        self.settle()
        self.assertTrue(self.menu.shift.is_open)

    @property
    def emu(self):
        return self.menu.kassa.kassa


class MenuButton(Base):
    def test_menu_button_enabled(self):
        self.menu.back_to_menu()
        b = self.menu.buttons["Смена"]
        self.assertTrue(b.isEnabled())
        b.click()
        self.assertIs(self.menu.stack.currentWidget(), self.menu.shift_page)
        self.assertIsInstance(self.page, ShiftPage)
        self.assertIn("Смена закрыта", self.page.header.text())
        self.assertTrue(self.page.btn_open.isEnabled())
        self.assertFalse(self.page.btn_close.isEnabled())
        self.page.btn_back.click()
        self.assertIs(self.menu.stack.currentWidget(), self.menu.menu_page)


class OpenClose(Base):
    def test_open_shift_flow(self):
        self.open_shift()
        shift = self.menu.shift.current()
        self.assertEqual(shift.number, 1)
        self.assertEqual((shift.opened_by, shift.opened_inn), ("Иванов И. И.", "740000000000"))
        rows = self.menu.shift.sj.counters(shift.id)
        self.assertEqual(len(rows), len(self.st.nozzles))
        self.assertTrue(all(r["start"] is not None for r in rows))
        self.assertTrue(self.emu.status().shift_open)               # касса открыла смену
        self.assertIn("Смена № 1 открыта", self.page.header.text())
        self.assertIn("Иванов И. И.", self.page.header.text())
        self.assertFalse(self.page.btn_open.isEnabled())
        self.assertTrue(self.page.btn_close.isEnabled())
        fuel = self.page.fuel_list.currentItem().text()           # таблица — по выбранному виду топлива + «Итого»
        self.assertEqual(self.page.counters_table.rowCount(), sum(n.fuel == fuel for n in self.st.nozzles) + 1)
        self.assertEqual(self.page.fuel_list.count(), len({n.fuel for n in self.st.nozzles}))
        self.assertEqual(self.page.status_label.text(), "Смена открыта")
        self.assertTrue(self.page.btn_open.isHidden())
        self.assertTrue(self.infos and self.infos[-1].startswith("Смена открыта"))

    def test_open_kassa_fails_yellow(self):
        self.emu.fail_next("no_paper")
        self.open_shift()
        note = self.menu.shift.current().kassa_note
        self.assertEqual(note, "Кончилась бумага в кассе")
        self.assertIn("Смена на кассе не открыта: Кончилась бумага в кассе — касса откроет её с первым чеком",
                      self.page.msg_label.text())

    def test_close_blocked_by_order(self):
        self.open_shift()
        self.st.find(1, 1).order = Order(PresetKind.VOLUME, D("10"), D("61.50"), payment="наличные")
        self.page.btn_close.click()
        self.settle()
        self.assertTrue(self.menu.shift.is_open)
        self.assertEqual(self.cash_calls, 0)
        self.assertIn("Закрыть смену нельзя — идут операции: ТРК 1 — заказ", self.infos[-1])

    def test_close_with_z(self):
        self.open_shift()
        kkt_shift = self.emu.status().shift_no
        self.page.btn_close.click()
        self.settle()
        self.assertEqual(self.cash_calls, 1)
        self.assertFalse(self.menu.shift.is_open)
        closed = self.menu.shift.sj.last_closed()
        self.assertIsNotNone(self.menu.shift.sj.cash(closed.id))           # движение денег записано
        self.assertTrue(closed.z_done)
        self.assertEqual(closed.z_shift, kkt_shift)
        self.assertFalse(self.emu.status().shift_open)
        folder = Path(self.tmp.name) / "reports"
        self.assertEqual(list(folder.glob("*.html")), [])
        files = list(folder.glob("*.pdf"))                              # автосохранение — PDF
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].name.startswith("Сменный отчёт №1 "))
        self.assertEqual(closed.report_path, str(files[0]))
        self.assertTrue(all(r["end"] is not None for r in self.menu.shift.sj.counters(closed.id)))
        rp = self.page.reports_page
        self.assertTrue(rp.isVisible())
        self.assertIsInstance(rp, ReportsPage)
        self.assertEqual(rp.reports.currentItem().text(), "Сменный отчёт")
        self.assertIn("Сменный отчёт № 1", rp.html())
        self.assertTrue(self.menu.buttons["Управление"].isEnabled())

    def test_close_z_fails(self):
        self.open_shift()

        def z(parent):
            self.emu.fail_next("no_paper")                  # отказ — на самой команде Z
            return "yes"
        ShiftPage.ask_z = staticmethod(z)
        self.page.btn_close.click()
        self.settle()
        self.assertTrue(self.menu.shift.is_open)
        self.assertEqual(self.infos[-1], "Z-отчёт не снят: Кончилась бумага в кассе. Смена не закрыта")
        self.assertTrue(self.menu.buttons["Управление"].isEnabled())
        rows = self.menu.shift.sj.counters(self.menu.shift.current().id)
        self.assertTrue(all(r["end"] is None and r["end_source"] == "none" for r in rows))   # на конец — стёрто

    def test_close_kkt_shift_closed_no_question(self):
        self.open_shift()
        self.emu.close_shift("Иванов И. И.", "")             # смену ККТ закрыли на самой кассе
        asked = []
        ShiftPage.ask_z = staticmethod(lambda parent: asked.append(1) or "yes")
        self.page.btn_close.click()
        self.settle()
        self.assertEqual(asked, [])
        self.assertFalse(self.menu.shift.is_open)
        closed = self.menu.shift.sj.last_closed()
        self.assertFalse(closed.z_done)
        self.assertTrue(closed.report_path)
        self.assertIn("Смена на кассе закрыта — Z-отчёт не снимается", self.infos[-1])

    def test_close_kkt_offline_asks_z(self):
        self.open_shift()
        self.emu.fail_next("offline")                        # состояние кассы не прочиталось — вопрос как раньше
        asked = []
        ShiftPage.ask_z = staticmethod(lambda parent: asked.append(1) or "yes")
        self.page.btn_close.click()
        self.settle()
        self.assertEqual(asked, [1])
        self.assertFalse(self.menu.shift.is_open)
        self.assertTrue(self.menu.shift.sj.last_closed().z_done)

    def test_close_no_z(self):
        self.open_shift()
        self.z_answer = "no"
        self.page.btn_close.click()
        self.settle()
        closed = self.menu.shift.sj.last_closed()
        self.assertFalse(self.menu.shift.is_open)
        self.assertFalse(closed.z_done)
        self.assertTrue(self.emu.status().shift_open)                       # Z не снимался

    def test_close_cancel_z(self):
        self.open_shift()
        self.z_answer = None
        self.page.btn_close.click()
        self.settle()
        self.assertTrue(self.menu.shift.is_open)
        self.assertTrue(self.menu.buttons["Управление"].isEnabled())
        rows = self.menu.shift.sj.counters(self.menu.shift.current().id)
        self.assertTrue(all(r["start"] is not None for r in rows))
        self.assertTrue(all(r["end"] is None and r["end_source"] == "none" for r in rows))   # смена не «сверена»

    def test_close_without_cash(self):
        self.open_shift()
        ShiftPage.edit_cash = staticmethod(lambda parent, service, config, journal: False)
        self.page.btn_close.click()
        self.settle()
        self.assertTrue(self.menu.shift.is_open)
        self.assertEqual(self.infos[-1], "Не введено движение наличных денег")

    def test_cash_cancel_aborts_close(self):
        self.open_shift()
        self.fake_cash(None, self.menu.shift, None, None)                   # движение уже записано
        ShiftPage.edit_cash = staticmethod(lambda parent, service, config, journal: False)
        for required in (True, False):
            self.menu.config["shift"]["cash_required"] = required
            self.page.btn_close.click()
            self.settle()
            self.assertTrue(self.menu.shift.is_open)
            self.assertTrue(self.menu.shift.sj.counters(self.menu.shift.current().id)[0]["end"] is None)
            self.assertTrue(self.menu.buttons["Управление"].isEnabled())
            self.assertTrue(self.emu.status().shift_open)
        self.assertEqual(self.infos, ["Смена открыта"])

    def test_settings_wait_for_closing(self):
        self.open_shift()
        kassa = self.menu.kassa

        def z(parent):
            self.assertIn("Смена — закрытие", self.menu._apply_blockers())
            with mock.patch("azsfront.ui.mainmenu.QMessageBox.information"):
                self.menu.settings_saved(kassa_config())
            return "yes"

        ShiftPage.ask_z = staticmethod(z)
        self.page.btn_close.click()
        self.settle()
        self.assertIsNotNone(self.menu._pending)                # настройки отложены до конца операций
        self.assertIs(self.menu.kassa, kassa)
        self.assertTrue(self.menu.shift.sj.last_closed().z_done)
        self.assertNotIn("Смена — закрытие", self.menu._apply_blockers())

    def test_opening_is_operation(self):
        self.page.btn_open.click()
        self.assertIn("Смена — открытие", self.menu._apply_blockers())     # ответ потока ещё в очереди событий
        self.settle()
        self.assertEqual(self.menu._apply_blockers(), [])

    def test_no_back_or_exit_while_busy(self):
        """Пока идут шаги открытия/закрытия, «Назад», Esc и выход из программы не работают."""
        self.page.btn_open.click()
        self.assertTrue(self.page.busy)
        self.assertFalse(self.page.btn_back.isEnabled())
        QTest.keyClick(self.page, Qt.Key_Escape)
        self.assertIs(self.menu.stack.currentWidget(), self.page)
        self.assertFalse(self.menu.close())                     # крестик / Alt+F4
        self.assertFalse(self.menu._closed)
        self.assertIs(self.menu.stack.currentWidget(), self.page)
        self.assertIn("Выход невозможен", self.page.busy_label.text())
        self.settle()
        self.assertTrue(self.menu.shift.is_open)
        self.assertTrue(self.page.btn_back.isEnabled())
        QTest.keyClick(self.page, Qt.Key_Escape)
        self.assertIsNot(self.menu.stack.currentWidget(), self.page)

    def test_report_not_saved_yellow(self):
        self.open_shift()
        bad = Path(self.tmp.name) / "file"
        bad.write_text("x", encoding="utf-8")
        self.menu.config["shift"] = {"reports_dir": str(bad)}           # папка — это файл: запись не удастся
        self.page.btn_close.click()
        self.settle()
        self.assertFalse(self.menu.shift.is_open)
        self.assertTrue(self.infos[-1].startswith("Сменный отчёт не сохранён: "))
        self.assertIn("Сменный отчёт не сохранён", self.page.msg_label.text())
        self.assertIsNone(self.menu.shift.sj.last_closed().report_path or None)
        r2 = Path(self.tmp.name) / "r2"
        ReportsPage.ask_save = staticmethod(lambda parent, path, filt: r2 / path.name)
        rp = self.page.reports_page
        rp.btn_excel.click()                                            # Excel сообщение не снимает
        self.assertIn("Сменный отчёт не сохранён", self.page.msg_label.text())
        rp.btn_pdf.click()
        self.assertNotIn("Сменный отчёт не сохранён", self.page.msg_label.text())
        files = list(r2.glob("*.pdf"))
        self.assertEqual(len(files), 1)
        self.assertEqual(self.menu.shift.sj.last_closed().report_path, str(files[0]))

    def test_report_builder_failure_does_not_hang_close(self):
        self.open_shift()
        with mock.patch("azsfront.ui.shiftpage.shift_doc", side_effect=ValueError("сбой построителя")):
            self.page.btn_close.click()
            self.settle()
        self.assertFalse(self.menu.shift.is_open)
        self.assertFalse(self.page.busy)
        self.assertEqual(self.infos[-1], "Сменный отчёт не сохранён: сбой построителя")

    def test_manual_pdf_of_open_shift_not_in_base(self):
        self.open_shift()
        ReportsPage.ask_save = staticmethod(lambda parent, path, filt: Path(self.tmp.name) / path.name)
        self.page.btn_report.click()
        self.page.reports_page.btn_pdf.click()
        self.assertEqual(len(list(Path(self.tmp.name).glob("*.pdf"))), 1)
        self.assertIsNone(self.menu.shift.current().report_path or None)

    def test_reports_button_last_pick(self):
        self.open_shift()
        rp = self.page.reports_page
        self.assertTrue(self.page.btn_reports.isEnabled())
        self.page.btn_reports.click()
        self.assertIs(self.page.inner.currentWidget(), rp)
        self.assertEqual(rp.reports.currentItem().text(), "Сменный отчёт")    # сменный — первым и сразу
        self.assertEqual(rp.from_box.currentData(), self.menu.shift.current().id)
        rp.reports.setCurrentRow(3)
        rp.btn_back.click()
        self.assertIs(self.page.inner.currentWidget(), self.page.main)
        self.page.btn_report.click()
        self.assertEqual(rp.reports.currentItem().text(), "Сменный отчёт")
        QTest.keyClick(rp, Qt.Key_Escape)
        self.assertIs(self.page.inner.currentWidget(), self.page.main)
        self.page.btn_reports.click()
        self.assertEqual(rp.reports.currentItem().text(), "Выручка и наличные")

    def test_reports_button_disabled_without_shifts(self):
        self.assertFalse(self.page.btn_reports.isEnabled())
        self.assertFalse(self.page.btn_report.isEnabled())

    def test_past_shifts(self):
        self.open_shift()
        self.z_answer = "no"
        self.page.btn_close.click()
        self.settle()
        self.open_shift()
        rp = self.page.reports_page
        self.page.btn_report.click()
        self.assertIn("Сменный отчёт № 2", rp.html())
        self.assertEqual(rp.from_box.count(), 2)
        rp.from_box.setCurrentIndex(1)                                  # прошлая смена
        self.assertIn("Сменный отчёт № 1", rp.html())


class NoKassa(Base):
    with_kassa = False

    def test_close_without_kassa_no_question(self):
        self.open_shift()
        self.z_answer = "yes"
        asked = []
        ShiftPage.ask_z = staticmethod(lambda parent: asked.append(1) or "yes")
        self.page.btn_close.click()
        self.settle()
        self.assertEqual(asked, [])
        self.assertFalse(self.menu.shift.is_open)
        self.assertFalse(self.menu.shift.sj.last_closed().z_done)


class Demo(unittest.TestCase):
    def test_demo_opens_shift(self):
        tmp = tempfile.TemporaryDirectory()
        journal = Journal(":memory:")
        cfg = migrate(default_config())[0]
        st = Station(runtime(cfg), journal)
        menu = MainMenu(st, cfg, journal, Path(tmp.name) / "config.json", demo=True)
        self.addCleanup(menu.gauges.stop)
        try:
            self.assertTrue(menu.shift.is_open)
            self.assertEqual(menu.shift.cashier(), ("Демо Кассир", ""))
            rows = menu.shift.sj.counters(menu.shift.current().id)
            self.assertEqual(len(rows), len(st.nozzles))
            self.assertTrue(all(r["start"] is not None for r in rows))     # имитаторы на связи с первого круга
        finally:
            menu.close()
            menu.deleteLater()
            journal.close()
            tmp.cleanup()


class Cash(unittest.TestCase):
    CFG = {"payments": {"наличные": {"kind": "cash"}, "карта": {"kind": "cashless"}}}

    def setUp(self):
        self.journal = Journal(":memory:")
        self.svc = ShiftService(self.journal, clock_now=lambda: datetime(2026, 10, 21, 20, 0, 0))
        self.shift = self.svc.sj.open("Иванов", "", "2026-10-21T08:00:00")
        with self.journal.lock:
            self.journal.db.execute("INSERT INTO fills (finished, pump, nozzle, volume, amount, payment) VALUES"
                                    " ('2026-10-21T09:00:00',1,1,'300','18508.90','наличные'),"
                                    " ('2026-10-21T10:00:00',1,1,'10','600.00','карта')")
            self.journal.db.commit()

    def tearDown(self):
        self.journal.close()

    def test_cash_dialog_saves(self):
        dlg = CashDialog(self.svc, self.CFG, self.journal)
        self.assertIn("18 508,90", dlg.lbl_fuel_cash.text())
        self.assertIn("600,00", dlg.lbl_cashless.text())
        dlg.to_bank.setText("18000,00")                 # «Инкассация» — одно поле (хранится как «сдано в банк»)
        self.assertIn("508,90", dlg.lbl_to_next.text())
        dlg.btn_save.click()
        self.assertEqual(dlg.result(), CashDialog.Accepted)
        mv = self.svc.sj.cash(self.shift.id)
        self.assertEqual((mv.to_bank, mv.to_office), (D("18000.00"), D(0)))
        self.assertEqual(mv.accepted_from_prev, D(0))
        self.assertEqual(mv.saved_at, "2026-10-21T20:00:00")
        again = CashDialog(self.svc, self.CFG, self.journal)              # записанное — в полях
        self.assertEqual(again.to_bank.text(), "18000,00")
        self.assertTrue(again.to_office.isHidden() and again.extra.isHidden())     # на экране два поля

    def test_cash_dialog_rejects_overdraw(self):
        dlg = CashDialog(self.svc, self.CFG, self.journal)
        dlg.show()
        dlg.to_bank.setText("19000.00")
        dlg.btn_save.click()
        self.assertEqual(dlg.error_label.text(), "Сдано больше, чем поступило")
        self.assertTrue(dlg.isVisible())
        self.assertIsNone(self.svc.sj.cash(self.shift.id))
        dlg.close()

    def test_cash_dialog_closed_shift(self):
        self.svc.close(False, None)
        dlg = CashDialog(self.svc, self.CFG, self.journal)
        self.assertEqual(dlg.state_label.text(), "Смена закрыта")
        self.assertFalse(dlg.extra.isEnabled())
        self.assertFalse(dlg.btn_save.isEnabled())


if __name__ == "__main__":
    unittest.main()


class NewLayout(Base):
    """Окно «Смена» по заданию 16.11.2026: шапка с темой, ТРК по видам топлива, «Реализация по рабочему месту»,
    одна кнопка смены, «Устройства», «Сменный отчёт» — в «Отчётах»."""

    def test_status_and_single_shift_button(self):
        self.page.refresh()
        self.assertEqual(self.page.status_label.text(), "Смена закрыта")
        self.assertFalse(self.page.btn_open.isHidden())
        self.assertTrue(self.page.btn_close.isHidden())
        self.open_shift()
        self.assertEqual(self.page.status_label.text(), "Смена открыта")
        self.assertTrue(self.page.btn_open.isHidden())
        self.assertFalse(self.page.btn_close.isHidden())

    def test_bottom_row(self):
        texts = [b.text() for b in (self.page.btn_measure, self.page.btn_cash, self.page.btn_reports,
                                    self.page.btn_prices, self.page.btn_devices, self.page.btn_back)]
        self.assertEqual(texts, ["Ручной замер топлива", "Инкассация", "Отчёты", "Цены ГСМ", "Устройства", "Выход"])
        self.assertTrue(self.page.btn_report.isHidden())          # сменный отчёт — первым пунктом «Отчётов»

    def test_realization_rows(self):
        self.open_shift()
        for name in ("Наличные", "Инкассация", "Остаток наличных", "Безналичные", "Итого", "0 позиций"):
            self.assertIn(name, self.page.real_rows)

    def test_devices_opens_service_window(self):
        seen = []
        orig = ShiftPage.__dict__["show_devices"]
        ShiftPage.show_devices = staticmethod(lambda parent, menu: seen.append(menu))
        self.addCleanup(setattr, ShiftPage, "show_devices", orig)
        self.page.btn_devices.setEnabled(True)
        self.page.btn_devices.click()
        self.assertEqual(seen, [self.menu])

    def test_devices_window_kassa_and_terminal(self):
        from azsfront.ui.devicesdialog import DevicesDialog
        self.open_shift()
        dlg = DevicesDialog(self.menu)
        self.assertEqual([dlg.tabs.tabText(i) for i in range(dlg.tabs.count())], ["Касса", "Платёжный терминал"])
        self.assertIs(dlg.kassa_page.service, self.menu.kassa)
        seen = []
        self.menu.open_settings = lambda page=None: seen.append(page)
        dlg.btn_settings.click()                                  # настройка оборудования — «Параметры → Устройства»
        self.assertEqual(seen, ["devices"])

    def test_counter_without_reading_shows_dash(self):
        self.open_shift()
        t = self.page.counters_table
        self.assertEqual(t.item(t.rowCount() - 1, 0).text(), "Итого")
        self.assertEqual(t.item(0, self.page.DIFF_COL).text(), "—")      # в открытой смене разницы ещё нет


class BoldTheme(unittest.TestCase):
    # тема — только в состоянии модуля: apply_theme на всё приложение перекрашивает окна, оставшиеся
    # от прошлых тестов, и в полном прогоне идёт десятки минут
    def setUp(self):
        from azsfront.ui import theme
        self.addCleanup(theme._state.update, dict(theme._state))

    def test_bold_theme_light_palette_bold_fonts(self):
        from azsfront.ui import theme
        self.assertEqual({k: v for k, v in theme.THEMES["bold"].items()}, theme.THEMES["light"])
        theme._state["name"] = "bold"
        self.assertTrue(theme.base_font().bold())
        self.assertTrue(theme.px_font(12).bold())
        self.assertIn("font-weight: bold", theme.build_qss())
        theme._state["name"] = "light"
        self.assertFalse(theme.base_font().bold())
