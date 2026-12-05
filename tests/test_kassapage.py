"""Окно «Касса»: состояние, смена, X/Z, внесение/выплата, ненапечатанные чеки."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from test_kassa_fuel import CONFIG  # noqa: E402
from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.kassa.emul import EmulKassa  # noqa: E402
from azsfront.kassa.fuel import FuelReceipts  # noqa: E402
from azsfront.kassa.journal import NO_RECEIPT, PRINTED, ReceiptJournal  # noqa: E402
from azsfront.kassa.service import KassaService  # noqa: E402
from azsfront.ui.kassapage import BLOCKED_Z, NO_KASSA, KassaPage  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
D = Decimal


class PageTest(unittest.TestCase):
    def setUp(self):
        self.journal = Journal(":memory:")
        self.emu = EmulKassa()
        self.svc = KassaService(self.emu, status_every=3600)
        self.svc.start()
        self.fr = FuelReceipts(CONFIG, ReceiptJournal(self.journal), self.svc)
        self.answer = True
        self.amount = D("500")
        self.asked = []
        self.page = self.make()

    def make(self, svc="default"):
        def yes(text):
            self.asked.append(text)
            return self.answer

        page = KassaPage(self.svc if svc == "default" else svc, self.fr if svc == "default" else None,
                         "Иванов И. И.", "", ask_yes=yes, ask_amount=lambda text: self.amount)
        page.show()
        self.settle(page)
        return page

    def tearDown(self):
        self.page.close()
        self.assertFalse(self.page.timer.isActive())        # закрытое окно не обновляется
        self.page.deleteLater()
        self.svc.stop()
        self.journal.close()

    def settle(self, page=None):
        for _ in range(3):
            self.assertTrue(self.svc.wait_idle())
            app.processEvents()
        (page or self.page).update_view()

    def fill(self, payment="наличные", amount="615.00"):
        row = {"pump": 1, "nozzle": 1, "fuel": "АИ-92", "price": "61.50", "volume": "10.00", "amount": amount,
               "prepaid": "", "accepted": "", "payment": payment}
        with self.journal.lock:
            cur = self.journal.db.execute(f"INSERT INTO fills ({','.join(row)}) VALUES "
                                          f"({','.join('?' * len(row))})", tuple(row.values()))
            self.journal.db.commit()
        rid = self.fr.on_fill({**row, "id": cur.lastrowid})
        self.settle()
        return rid

    def test_status_shown(self):
        self.page.btn_open.click()
        self.settle()
        text = self.page.status_label.text()
        self.assertIn("Связь: есть", text)
        self.assertIn("Смена № 1 открыта", text)
        self.assertIn("Наличных в кассе: 0,00 ₽", text)

    def test_x_z_cash_in_out(self):
        self.page.btn_open.click()
        self.settle()
        self.page.btn_in.click()
        self.settle()
        self.assertEqual(self.emu.status().cash, D("500"))
        self.amount = D("200")
        self.page.btn_out.click()
        self.settle()
        self.assertEqual(self.emu.status().cash, D("300"))
        self.page.btn_x.click()
        self.settle()
        self.assertIn("X-ОТЧЁТ", self.emu.printed[-1])
        self.page.btn_z.click()
        self.settle()
        self.assertEqual(self.asked[-1], "Закрыть смену на кассе и снять Z-отчёт?")
        self.assertFalse(self.emu.status().shift_open)
        self.assertIn("Смена закрыта", self.page.status_label.text())

    def test_cancel_amount(self):
        self.amount = None
        self.page.btn_in.click()
        self.settle()
        self.assertEqual(self.emu.status().cash, D("0"))

    def test_z_confirm_no(self):
        self.page.btn_open.click()
        self.settle()
        self.answer = False
        self.page.btn_z.click()
        self.settle()
        self.assertTrue(self.emu.status().shift_open)

    def test_z_blocked_by_unprinted(self):
        self.emu.fail_next("no_paper")
        self.fill()
        self.page.btn_z.click()
        self.settle()
        self.assertEqual(self.page.error_label.text(), BLOCKED_Z)
        self.assertEqual(self.asked, [])

    def test_kassa_error_shown(self):
        self.emu.fail_next("no_paper")
        self.page.btn_x.click()
        self.settle()
        self.assertEqual(self.page.error_label.text(), "Кончилась бумага в кассе")

    def test_retry_and_close_without_receipt(self):
        self.emu.fail_next("no_paper")
        rid = self.fill()
        self.page.update_view()
        self.assertEqual(self.page.row_ids()[0], rid)          # ненапечатанные — сверху
        self.page.select(rid)
        self.assertEqual(self.page.btn_retry.text(), "Повторить")
        self.page.btn_retry.click()
        self.settle()
        self.assertEqual(self.fr.journal.get(rid)["state"], PRINTED)
        self.emu.fail_next("no_paper")
        rid2 = self.fill()
        self.page.update_view()
        self.page.select(rid2)
        self.page.btn_skip.click()
        self.settle()
        self.assertEqual(self.asked[-1], "Закрыть чек без печати? Продажа останется без чека.")
        self.assertEqual(self.fr.journal.get(rid2)["state"], NO_RECEIPT)

    def test_choice_row_buttons(self):
        rid = self.fill(payment="наличные с выбором")
        self.page.update_view()
        self.page.select(rid)
        self.assertEqual((self.page.btn_retry.text(), self.page.btn_skip.text()), ("Чек", "Без чека"))
        self.page.btn_retry.click()
        self.settle()
        self.assertEqual(self.fr.journal.get(rid)["state"], PRINTED)

    def test_busy_disables_buttons(self):
        import threading
        release = threading.Event()
        self.svc.submit("wait", lambda k: release.wait(2))
        self.page.update_view()
        self.assertFalse(self.page.btn_x.isEnabled())
        self.assertEqual(self.page.busy_label.text(), "Касса работает…")
        release.set()
        self.settle()
        self.assertTrue(self.page.btn_x.isEnabled())

    def test_no_kassa_text(self):
        page = self.make(svc=None)
        self.assertEqual(page.status_label.text(), NO_KASSA)
        self.assertEqual(NO_KASSA, "Касса не подключена (Параметры системы → Устройства → Касса)")
        self.assertFalse(page.btn_x.isVisibleTo(page))
        page.close()


class MenuItemTest(unittest.TestCase):
    def test_menu_item_ready_and_opens(self):
        journal = Journal(":memory:")
        st = Station(default_config(), journal)
        w = Workstation(st, default_config(), journal)
        w.show()
        try:
            self.assertTrue(w.panel.items["Чеки"].isEnabled())
            w.open_page("Чеки")
            self.assertTrue(w.overlay.isVisible())
            self.assertIsInstance(w.overlay.body, KassaPage)
            self.assertEqual(w.overlay.body.status_label.text(), NO_KASSA)
            w.overlay.close_overlay()
        finally:
            close_ws(w)
            journal.close()


if __name__ == "__main__":
    unittest.main()
