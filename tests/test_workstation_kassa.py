"""Касса на рабочем месте: чек в конце налива, ЧЕК / БЕЗ ЧЕКА, сообщения кассы, служба в главном меню."""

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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Order, Station, default_config  # noqa: E402
from azsfront.kassa.emul import EmulKassa  # noqa: E402
from azsfront.kassa.journal import CHOICE, ERROR, NO_RECEIPT, PENDING, PRINTED, RESTART_TEXT, ReceiptJournal  # noqa: E402
from azsfront.kassa.service import KassaService  # noqa: E402
from azsfront.protocols.common import FillResult, PresetKind  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.orderlogic import Unit  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
D = Decimal


def kassa_config(choice: bool = False) -> dict:
    cfg = migrate(default_config())[0]
    cfg["legal_entities"] = [{"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}]
    cfg["kassa"] = {"driver": "emul", "legal_entity": 1, "status_every": 3600}
    cfg.setdefault("workstation", {})["cashier"] = "Иванов И. И."
    cfg["payments"]["наличные"]["allow_no_receipt"] = choice
    return cfg


class Base(unittest.TestCase):
    choice = False

    def setUp(self):
        self.journal = Journal(":memory:")
        self.cfg = runtime(kassa_config(self.choice))
        self.st = Station(self.cfg, self.journal)
        self.emu = EmulKassa()
        self.svc = KassaService(self.emu, status_every=3600)
        self.w = self.make_ws()

    def make_ws(self) -> Workstation:
        w = Workstation(self.st, self.cfg, self.journal, kassa=self.svc)
        self.svc.start()
        w.resize(1280, 1024)
        w.show()
        self.settle()
        return w

    def tearDown(self):
        close_ws(self.w)
        self.svc.stop()
        self.journal.close()

    def settle(self):
        for _ in range(3):
            self.assertTrue(self.svc.wait_idle())
            app.processEvents()
        if hasattr(self, "w"):
            self.w.tick()

    def fill(self, pump=1, payment="наличные", volume="10.00", amount="615.00") -> dict:
        nz = self.st.find(pump, 1)
        order = Order(PresetKind.VOLUME, D(volume), D("61.50"), prepaid=D(amount), payment=payment)
        row = self.journal.add(nz, order, FillResult(D(volume), D(amount), D("61.50")))
        self.w.events.emit("fill", (nz, row))
        self.settle()
        return row

    def messages(self) -> dict:
        return {m.key: m.text for m in self.w.board.active(self.w.clock())}

    def last(self) -> dict:
        rj = ReceiptJournal(self.journal)
        return rj.since("2000-01-01")[-1]


class FillReceipt(Base):
    def test_fill_prints_receipt(self):
        self.fill()
        self.assertEqual(self.last()["state"], PRINTED)
        self.assertIn("КАССОВЫЙ ЧЕК / ПРИХОД", self.emu.printed[-1])
        self.assertEqual(self.w.active_operations(), [])

    def test_tech_fill_no_receipt(self):
        self.fill(payment="технологический отпуск")
        self.assertEqual(ReceiptJournal(self.journal).since("2000-01-01"), [])

    def test_failed_receipt_message_and_retry(self):
        self.emu.fail_next("no_paper")
        self.fill()
        rid = self.last()["id"]
        self.assertEqual(self.last()["state"], ERROR)
        self.assertEqual(self.messages()[f"receipt:{rid}"], "ТРК 1: чек не напечатан — Кончилась бумага в кассе")
        self.assertEqual(self.w.active_operations(), [])            # ошибка чека не держит выход
        self.w.receipts.print_receipt(rid)
        self.settle()
        self.assertEqual(self.last()["state"], PRINTED)
        self.assertNotIn(f"receipt:{rid}", self.messages())

    def test_kassa_offline_message_clears(self):
        self.emu.fail_mode("offline")
        self.svc.refresh()
        self.settle()
        self.assertEqual(self.messages()["kassa:link"], "Касса не отвечает")
        self.assertEqual(self.w.status.indicator_state("kkt"), "bad")
        self.emu.fail_mode(None)
        self.svc.refresh()
        self.settle()
        self.assertNotIn("kassa:link", self.messages())
        self.assertEqual(self.w.status.indicator_state("kkt"), "ok")

    def test_offline_receipt_then_retry(self):
        self.emu.fail_mode("offline")
        self.fill()
        rid = self.last()["id"]
        self.assertEqual(self.last()["state"], ERROR)
        self.emu.fail_mode(None)
        self.w.receipts.print_receipt(rid)
        self.settle()
        self.assertEqual(self.last()["state"], PRINTED)

    def test_auto_open_shift_yellow(self):
        self.fill()
        self.assertEqual(self.messages().get("kassa:info"), "Касса: открыта смена № 1")

    def test_shift_soon_24h(self):
        self.fill()
        self.emu.now = lambda: __import__("datetime").datetime.now() + __import__("datetime").timedelta(hours=23)
        self.svc.refresh()
        self.settle()
        self.assertIn("kassa:z_soon", self.messages())
        self.emu.now = lambda: __import__("datetime").datetime.now() + __import__("datetime").timedelta(hours=25)
        self.svc.refresh()
        self.settle()
        self.assertEqual(self.messages()["kassa:24h"], "Смена на кассе больше 24 часов — снимите Z-отчёт")
        self.assertNotIn("kassa:z_soon", self.messages())


class Choice(Base):
    choice = True

    def test_choice_buttons_and_block(self):
        self.fill()
        self.w.select(1)
        self.w.refresh()
        p = self.w.panel
        self.assertIn("ждёт чека", self.w.posts.view_of(1).problem)
        self.assertTrue(p.btn_receipt.isVisibleTo(self.w))
        self.assertTrue(p.btn_no_receipt.isVisibleTo(self.w))
        self.assertFalse(p.btn_order.isVisibleTo(self.w))
        self.w.open_order(1, unit=Unit.LITERS)
        self.assertIsNone(self.w.basis_dialog)
        self.assertEqual(self.messages()["op:1"], "ТРК 1: сначала чек за прошлый налив")
        p.btn_no_receipt.click()
        self.settle()
        self.assertEqual((self.last()["state"], self.last()["decided_by"]), (NO_RECEIPT, "operator"))
        self.w.refresh()
        self.assertTrue(p.btn_order.isVisibleTo(self.w))
        self.assertFalse(p.btn_receipt.isVisibleTo(self.w))
        self.assertEqual(self.emu.printed, [])

    def test_receipt_button(self):
        self.fill()
        self.w.select(1)
        self.w.refresh()
        self.w.panel.btn_receipt.click()
        self.settle()
        self.assertEqual(self.last()["state"], PRINTED)

    def test_enter_prints_waiting(self):
        self.fill()
        self.w.select(1)
        QTest.keyClick(self.w, Qt.Key_Return)
        self.settle()
        self.assertEqual(self.last()["state"], PRINTED)
        self.assertIsNone(self.w.basis_dialog)

    def test_exit_blocked_while_choice(self):
        self.fill()
        self.assertIn("ТРК 1 — чек", self.w.active_operations())
        self.assertFalse(self.w.confirm_exit())


class Detach(unittest.TestCase):
    def test_service_outliving_workstation_is_quiet(self):
        """Служба кассы пережила рабочее место (зависшая касса, стенд): её события не идут в удалённое окно."""
        import contextlib
        import io
        from PySide6.QtCore import QCoreApplication, QEvent
        journal = Journal(":memory:")
        cfg = runtime(kassa_config())
        svc = KassaService(EmulKassa(), status_every=3600)
        w = Workstation(Station(cfg, journal), cfg, journal, kassa=svc)
        svc.start()
        self.assertTrue(svc.wait_idle())
        w.shutdown()
        w.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc.refresh()
            svc.submit("report_x", lambda k: k.report_x("Иванов", ""))
            self.assertTrue(svc.wait_idle())
        svc.stop()
        journal.close()
        self.assertEqual(err.getvalue(), "")


class ReviewWorkstation(Base):
    choice = True

    def test_enter_on_orderless_choice_does_not_print(self):
        self.fill(payment="")
        self.w.select(1)
        QTest.keyClick(self.w, Qt.Key_Return)
        self.settle()
        self.assertEqual(self.last()["state"], CHOICE)
        self.assertEqual(self.messages()["op:1"], "ТРК 1: выберите «Чек» или «Без чека» за налив без заказа")

    def test_fill_exception_keeps_emergency_message(self):
        self.w.receipts.on_fill = lambda row: 1 / 0
        nz = self.st.find(1, 1)
        row = {"id": 1, "pump": 1, "payment": "наличные", "amount": "615.00",
               "counter_check": "аварийный сброс: данные с дисплея ТРК", "cash_return": D("10")}
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            self.w.events.emit("fill", (nz, row))
            self.settle()
        self.assertIn("emergency:1", self.messages())
        self.assertTrue(self.messages()["receipt:fill:1"].startswith("ТРК 1: чек не создан — "))


class StartState(unittest.TestCase):
    def test_offline_at_start_shown_and_no_false_shift(self):
        journal = Journal(":memory:")
        cfg = runtime(kassa_config())
        emu = EmulKassa()
        emu.open_shift("Иванов", "")
        svc = KassaService(emu, status_every=3600)
        svc.start()
        self.assertTrue(svc.wait_idle())                       # первое событие ушло в заглушку (окна ещё нет)
        w = Workstation(Station(cfg, journal), cfg, journal, kassa=svc)
        try:
            for _ in range(3):
                self.assertTrue(svc.wait_idle())
                app.processEvents()
            self.assertEqual(w.status.indicator_state("kkt"), "ok")
            self.assertEqual(w._kassa_shift, 1)
            emu.fail_mode("offline")
            w2 = Workstation(Station(cfg, journal), cfg, journal, kassa=svc)
            for _ in range(3):
                self.assertTrue(svc.wait_idle())
                app.processEvents()
            msgs = {m.key: m.text for m in w2.board.active(w2.clock())}
            self.assertEqual(msgs.get("kassa:link"), "Касса не отвечает")
            close_ws(w2)
        finally:
            close_ws(w)
            svc.stop()
            journal.close()


class Restart(unittest.TestCase):
    def test_restart_recovers_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Journal(Path(tmp) / "j.sqlite3")
            rid = ReceiptJournal(journal).add(1, 2, "наличные", D("615.00"), PENDING)
            cfg = runtime(kassa_config())
            st = Station(cfg, journal)
            svc = KassaService(EmulKassa(), status_every=3600)
            w = Workstation(st, cfg, journal, kassa=svc)
            try:
                msgs = {m.key: m.text for m in w.board.active(w.clock())}
                self.assertEqual(msgs[f"receipt:{rid}"], f"ТРК 2: чек не напечатан — {RESTART_TEXT}")
                self.assertEqual(ReceiptJournal(journal).get(rid)["state"], ERROR)
            finally:
                close_ws(w)
                svc.stop()
                journal.close()


class Menu(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Journal(":memory:")
        self.cfg = kassa_config(choice=True)
        self.st = Station(runtime(self.cfg), self.journal)
        self.menu = MainMenu(self.st, self.cfg, self.journal, Path(self.tmp.name) / "config.json")
        self.addCleanup(self.menu.gauges.stop)

    def tearDown(self):
        if self.menu.workstation is not None and self.menu.workstation.active_operations():
            for r in ReceiptJournal(self.journal).unfinished():
                ReceiptJournal(self.journal).set_state(r["id"], NO_RECEIPT)
        self.menu.close()
        self.menu.deleteLater()
        self.journal.close()
        self.tmp.cleanup()

    def test_menu_creates_service(self):
        self.assertIsInstance(self.menu.kassa, KassaService)
        self.menu._show_workstation()
        self.assertIs(self.menu.workstation.kassa, self.menu.kassa)

    def test_apply_config_waits_for_receipt(self):
        self.menu._show_workstation()
        ws = self.menu.workstation
        nz = self.menu.station.find(1, 1)
        order = Order(PresetKind.VOLUME, D("10"), D("61.50"), prepaid=D("615.00"), payment="наличные")
        row = self.journal.add(nz, order, FillResult(D("10.00"), D("615.00"), D("61.50")))
        ws.events.emit("fill", (nz, row))
        app.processEvents()
        svc = self.menu.kassa
        with mock.patch("azsfront.ui.mainmenu.QMessageBox.information"):
            self.menu.settings_saved(kassa_config())
        self.assertIs(self.menu.kassa, svc)
        self.assertIsNotNone(self.menu._pending)
        ws.receipts.no_receipt(ws.receipts.waiting(1))         # чек решён — отложенные настройки применяются
        self.menu._show_workstation()
        self.assertIsNone(self.menu._pending)
        self.assertIsNot(self.menu.kassa, svc)
        self.assertIsNone(svc._thread)

    def test_apply_config_restarts_service(self):
        old = self.menu.kassa
        self.assertTrue(self.menu.apply_config(kassa_config()))
        self.assertIsNot(self.menu.kassa, old)
        self.assertIsNone(old._thread)                  # старая служба остановлена, порт свободен

    def test_menu_stops_service_on_close(self):
        svc = self.menu.kassa
        self.menu.close()
        self.assertIsNone(svc._thread)

    def test_no_kassa_section(self):
        cfg = migrate(default_config())[0]
        menu = MainMenu(Station(runtime(cfg), self.journal), cfg, self.journal, Path(self.tmp.name) / "c.json")
        self.addCleanup(menu.gauges.stop)
        try:
            self.assertIsNone(menu.kassa)
            menu._show_workstation()
            self.assertIsNone(menu.workstation.receipts)
        finally:
            menu.close()
            menu.deleteLater()


if __name__ == "__main__":
    unittest.main()
