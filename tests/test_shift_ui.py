"""Смена на рабочем месте: запрет заказа при закрытой смене, сообщения, «Статистика смены», «Движение наличных»
в «Управлении», окно «Цены ГСМ», цена в «Параметрах системы» только для чтения при открытой смене."""

import json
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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QLabel  # noqa: E402

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.shift.prices import CLOSED_ONLY, sent_text  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.pages import ActPage  # noqa: E402
from azsfront.ui.pricesdialog import PricesDialog  # noqa: E402
from azsfront.ui.salespage import SalesPage  # noqa: E402
from azsfront.ui.settings.pages_fuel import PRICE_LOCKED_TIP  # noqa: E402
from azsfront.ui.settings.window import SettingsWindow  # noqa: E402
from azsfront.ui.shiftpage import ReportView, ShiftPage  # noqa: E402
from azsfront.ui.sidebar import READY  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

CLOSED_BOARD = "Смена закрыта — откройте смену (главное меню → Смена)"


def wait(cond, timeout=30.0):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("не дождались")
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.journal = Journal(":memory:")
        self.cfg = migrate(default_config())[0]
        self.cfg.setdefault("workstation", {})["cashier"] = "Иванов И. И."
        self.path.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
        self.st = Station(runtime(self.cfg), self.journal)
        for line in self.st.lines:
            line.open()
        self.st.poll_once()
        self.menu = MainMenu(self.st, self.cfg, self.journal, self.path)
        self.addCleanup(self.menu.gauges.stop)

    def tearDown(self):
        for nz in self.menu.station.nozzles:
            nz.order = None
        if self.menu.workstation is not None:
            for d in (self.menu.workstation.basis_dialog, self.menu.workstation.order_dialog):
                if d is not None:
                    d.reject()
        self.menu.close()
        self.menu.deleteLater()
        app.processEvents()
        self.journal.close()
        self.tmp.cleanup()

    def ws(self) -> Workstation:
        self.menu._show_workstation()           # «Управление» при закрытой смене (смена закрылась при открытом окне)
        return self.menu.workstation

    def open_shift(self):
        self.menu.shift.open(self.menu.station, "Петров П. П.", "")


class Orders(Base):
    def test_order_refused_when_closed(self):
        w = self.ws()
        w.open_order(1)
        self.assertIsNone(w.basis_dialog)
        self.assertEqual(w.board._items["op:1"].text, "Смена закрыта — заказ не принимается")
        self.open_shift()
        w.board.clear("op:1")
        w.open_order(1)
        self.assertIsNotNone(w.basis_dialog)

    def test_closed_message_on_board(self):
        w = self.ws()
        w.tick()
        self.assertTrue(w.board.has("shift:closed"))
        m = w.board._items["shift:closed"]
        self.assertEqual((m.level, m.text), (Level.RED, CLOSED_BOARD))
        self.open_shift()
        w.tick()
        self.assertFalse(w.board.has("shift:closed"))
        self.assertFalse(w.board.has("shift:kassa"))
        sid = self.menu.shift.current().id
        self.menu.shift.sj.set_kassa_note(sid, "Кончилась бумага в кассе")
        w.tick()
        m = w.board._items["shift:kassa"]
        self.assertEqual(m.level, Level.YELLOW)
        self.assertEqual(m.text, "Смена на кассе не открыта: Кончилась бумага в кассе — касса откроет её с первым чеком")
        self.menu.shift.sj.set_kassa_note(sid, "")
        w.tick()
        self.assertFalse(w.board.has("shift:kassa"))

    def test_without_shift_no_check(self):
        w = Workstation(self.st, runtime(self.cfg), self.journal)
        try:
            w.tick()
            self.assertFalse(w.board.has("shift:closed"))
            w.open_order(1)
            self.assertIsNotNone(w.basis_dialog)
            w.basis_dialog.reject()
        finally:
            w.shutdown()
            w.deleteLater()

    def test_receipts_use_shift_journal(self):
        from azsfront.kassa.emul import EmulKassa
        from azsfront.kassa.service import KassaService
        svc = KassaService(EmulKassa(), status_every=3600)
        w = Workstation(self.st, runtime(self.cfg), self.journal, kassa=svc, shift=self.menu.shift)
        try:
            self.assertIs(w.receipts.shifts, self.menu.shift.sj)
        finally:
            w.shutdown()
            w.deleteLater()
            svc.stop()


class KassaCashier(Base):
    def test_kassa_window_uses_shift_senior(self):
        from azsfront.kassa.emul import EmulKassa
        from azsfront.kassa.service import KassaService
        self.open_shift()
        emu = EmulKassa()
        svc = KassaService(emu, status_every=3600)
        svc.start()
        w = Workstation(self.st, runtime(self.cfg), self.journal, kassa=svc, shift=self.menu.shift)
        try:
            w.open_page("Чеки")
            page = w.overlay.body
            self.assertTrue(svc.wait_idle())
            page.update_view()
            page.btn_x.click()
            self.assertTrue(svc.wait_idle())
            self.assertTrue(emu.printed)
            self.assertIn("Кассир Петров П. П.", emu.printed[-1])
            self.assertNotIn("Иванов", emu.printed[-1])
            w.overlay.close_overlay()
        finally:
            w.shutdown()
            w.deleteLater()
            svc.stop()


class Pages(Base):
    def test_tiles_ready(self):
        self.assertIn("Статистика смены", READY)
        self.assertIn("Инкассация", READY)
        w = self.ws()
        self.assertTrue(w.panel.items["Статистика смены"].isEnabled())
        self.assertTrue(w.panel.items["Инкассация"].isEnabled())

    def test_cash_from_workstation(self):
        calls = []
        orig = Workstation.__dict__["edit_cash"]
        self.addCleanup(lambda: setattr(Workstation, "edit_cash", orig))
        Workstation.edit_cash = staticmethod(lambda parent, service, config, journal: calls.append(service))
        w = self.ws()
        w.open_page("Инкассация")
        self.assertEqual(calls, [self.menu.shift])

    def test_statistics_no_shifts(self):
        w = self.ws()
        w.open_page("Статистика смены")
        self.assertTrue(w.overlay.isVisible())
        labels = [lb.text() for lb in w.overlay.findChildren(QLabel)]
        self.assertIn("Смен ещё не было", labels)

    def test_statistics_current_shift(self):
        self.open_shift()
        w = self.ws()
        w.open_page("Статистика смены")
        views = w.overlay.findChildren(ReportView)
        self.assertEqual(len(views), 1)
        view = views[0]
        self.assertFalse(hasattr(view, "btn_past"))
        self.assertIn("Сменный отчёт № 1", view.html())
        view.back.emit()
        self.assertFalse(w.overlay.isVisible())

    def test_statistics_last_closed(self):
        self.open_shift()
        self.menu.shift.close(False, None)
        self.open_shift()
        self.menu.shift.close(False, None)
        w = self.ws()
        w.open_page("Статистика смены")
        view = w.overlay.findChildren(ReportView)[0]
        self.assertIn("Сменный отчёт № 2", view.html())

    def test_act_period_from_shift(self):
        self.open_shift()
        w = self.ws()
        w.open_page("Акт технологического отпуска")
        act = w.overlay.findChildren(ActPage)[0]
        opened = datetime.fromisoformat(self.menu.shift.current().opened_at)
        self.assertEqual(act.start.dateTime().toPython().replace(microsecond=0), opened)

    def test_act_period_last_closed(self):
        self.open_shift()
        closed = self.menu.shift.close(False, None)
        w = self.ws()
        w.open_page("Акт технологического отпуска")
        act = w.overlay.findChildren(ActPage)[0]
        self.assertEqual(act.start.dateTime().toPython(), datetime.fromisoformat(closed.opened_at))
        self.assertEqual(act.end.dateTime().toPython(), datetime.fromisoformat(closed.closed_at))

    def test_sales_page_shift_period(self):
        self.open_shift()
        w = self.ws()
        w.open_page("Продажи")
        page = w.overlay.findChildren(SalesPage)[0]
        self.assertTrue(page.by_shift.isChecked())
        opened = datetime.fromisoformat(self.menu.shift.current().opened_at)
        self.assertEqual(page.start.dateTime().toPython().replace(microsecond=0), opened)
        self.assertEqual(page.by, "Петров П. П.")              # старший открытой смены


class Prices(Base):
    def setUp(self):
        super().setUp()
        self.asked = []
        orig = PricesDialog.__dict__["ask_confirm"]
        self.addCleanup(lambda: setattr(PricesDialog, "ask_confirm", orig))
        PricesDialog.ask_confirm = staticmethod(lambda parent, lines, warnings: self.asked.append(lines) or True)
        PricesDialog.BROADCAST_WAIT_S = 5.0

    def row(self, dlg, name):
        return next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 0).text() == name)

    def test_prices_readonly_when_open(self):
        self.open_shift()
        dlg = PricesDialog(self.menu)
        r = self.row(dlg, "АИ-92")
        self.assertEqual(dlg.table.item(r, 1).text(), "61,50")
        self.assertFalse(dlg.table.item(r, 2).flags() & Qt.ItemIsEditable)
        self.assertEqual(dlg.state_label.text(), CLOSED_ONLY)
        self.assertFalse(dlg.btn_save.isEnabled())

    def test_prices_bad_value(self):
        dlg = PricesDialog(self.menu)
        dlg.table.item(self.row(dlg, "АИ-92"), 2).setText("abc")
        dlg.btn_save.click()
        self.assertIn("«АИ-92»", dlg.error_label.text())
        self.assertEqual(self.asked, [])
        self.assertEqual(self.menu.shift.sj.price_changes(), [])

    def test_prices_bad_precision_and_huge(self):
        """«61,545» не округляется молча, огромная цена — не исключение в слоте: отказ с текстом."""
        dlg = PricesDialog(self.menu)
        for text in ("61,545", "1e30"):
            dlg.table.item(self.row(dlg, "АИ-92"), 2).setText(text)
            dlg.save()
            self.assertIn("«АИ-92»: Цена — число больше нуля", dlg.error_label.text())
        self.assertEqual(self.asked, [])
        self.assertEqual(self.menu.shift.sj.price_changes(), [])

    def test_prices_save_and_broadcast(self):
        old_station = self.menu.station
        dlg = PricesDialog(self.menu)
        dlg.table.item(self.row(dlg, "АИ-92"), 2).setText("62,00")
        dlg.btn_save.click()
        self.assertEqual(self.asked, [["АИ-92: 61,50 → 62,00"]])
        wait(lambda: not dlg.busy)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(next(f for f in saved["fuels"] if f["name"] == "АИ-92")["price"], "62.00")
        self.assertIsNot(self.menu.station, old_station)            # станция пересобрана
        ai92 = [nz for nz in self.menu.station.nozzles if nz.fuel == "АИ-92"]
        self.assertTrue(ai92 and all(nz.price == D("62.00") for nz in ai92))
        rows = self.menu.shift.sj.price_changes()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["by"], "Иванов И. И.")
        sent = rows[0]["sent"]
        self.assertEqual(len(sent["ok"]) + len(sent["failed"]), len(ai92))
        self.assertEqual(dlg.result_label.text(), sent_text(sent["ok"], sent["failed"]))
        self.assertEqual(dlg.result_label.text(), "Цены разосланы на ТРК")
        for nz in ai92:
            if nz.line.emulator:
                self.assertEqual(nz.line.emulator.nozzles[nz.addr].price, D("62.00"))

    def test_prices_keep_pending_settings(self):
        import copy
        pending = copy.deepcopy(self.menu.config)
        pending["station"] = "АЗС Новая"
        next(f for f in pending["fuels"] if f["name"] == "АИ-92")["price"] = "61.70"
        self.menu._pending = pending                # сохранены в «Параметрах», ещё не применены
        dlg = PricesDialog(self.menu)
        r = self.row(dlg, "АИ-92")
        self.assertEqual(dlg.table.item(r, 1).text(), "61,70")
        dlg.table.item(r, 2).setText("62,00")
        dlg.btn_save.click()
        self.assertEqual(self.asked, [["АИ-92: 61,70 → 62,00"]])
        wait(lambda: not dlg.busy)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["station"], "АЗС Новая")
        self.assertEqual(next(f for f in saved["fuels"] if f["name"] == "АИ-92")["price"], "62.00")
        self.assertEqual(self.menu.config["station"], "АЗС Новая")      # применены вместе с ценами
        self.assertIsNone(self.menu._pending)
        row = self.menu.shift.sj.price_changes()[0]
        self.assertEqual((row["old_price"], row["new_price"]), (D("61.70"), D("62.00")))

    def test_prices_cancel_confirm(self):
        PricesDialog.ask_confirm = staticmethod(lambda parent, lines, warnings: False)
        old_station = self.menu.station
        dlg = PricesDialog(self.menu)
        dlg.table.item(self.row(dlg, "АИ-92"), 2).setText("62,00")
        dlg.btn_save.click()
        self.assertIs(self.menu.station, old_station)
        self.assertEqual(self.menu.shift.sj.price_changes(), [])

    def test_shiftpage_prices_button(self):
        calls = []
        orig = ShiftPage.__dict__["edit_prices"]
        self.addCleanup(lambda: setattr(ShiftPage, "edit_prices", orig))
        ShiftPage.edit_prices = staticmethod(lambda parent, menu: calls.append(menu))
        self.menu.open_shift_page()
        page = self.menu.shift_page
        self.assertTrue(page.btn_prices.isEnabled())
        page.btn_prices.click()
        self.assertEqual(calls, [self.menu])


class Settings(Base):
    def test_settings_price_readonly(self):
        w = SettingsWindow(None, self.cfg, self.path, shift_open=True)
        page = w.pages["fuel"]
        item = page.table.item(0, page.COL_PRICE)
        self.assertFalse(item.flags() & Qt.ItemIsEditable)
        self.assertEqual(item.toolTip(), PRICE_LOCKED_TIP)
        self.assertEqual(PRICE_LOCKED_TIP, "Цена меняется при закрытой смене (Смена → Цены ГСМ)")
        w2 = SettingsWindow(None, self.cfg, self.path)
        p2 = w2.pages["fuel"]
        self.assertTrue(p2.table.item(0, p2.COL_PRICE).flags() & Qt.ItemIsEditable)

    def test_new_fuel_price_editable_when_open(self):
        w = SettingsWindow(None, self.cfg, self.path, shift_open=True)
        page = w.pages["fuel"]
        page._add()
        last = page.table.rowCount() - 1
        self.assertTrue(page.table.item(last, page.COL_PRICE).flags() & Qt.ItemIsEditable)
        self.assertFalse(page.table.item(0, page.COL_PRICE).flags() & Qt.ItemIsEditable)

    def test_menu_passes_shift_open(self):
        self.open_shift()
        with mock.patch("azsfront.ui.mainmenu.SettingsWindow") as sw:
            sw.return_value.exec.return_value = 0
            self.menu.open_settings()
        self.assertTrue(sw.call_args.kwargs["shift_open"])


if __name__ == "__main__":
    unittest.main()
