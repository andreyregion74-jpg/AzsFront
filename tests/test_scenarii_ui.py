"""Сценарии продаж на рабочем месте: закрытая смена, закрытие смены с неоплаченной постоплатой.

Хелперы модуля (журнал, рабочее место, ожидание) — общие для классов следующих задач плана."""

import os
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QDialog  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import SHIFT_CLOSED_TEXT, Journal, Order, Station, default_config  # noqa: E402
from azsfront.kassa.emul import EmulKassa  # noqa: E402
from azsfront.kassa.service import KassaService  # noqa: E402
from azsfront.protocols.common import FillResult, PresetKind  # noqa: E402
from azsfront.shift.service import ShiftService  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.postmodel import fmt_money  # noqa: E402
from azsfront.ui.postpanel import MOVE_SENT_TIP  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
D = Decimal

_journals: list = []                    # закрываются после модуля — без ResourceWarning в выводе


def new_journal() -> Journal:
    j = Journal(":memory:")
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()


def make_config() -> dict:
    return runtime(migrate(default_config())[0])


def make_ws(case: unittest.TestCase, journal: Journal, cfg: dict | None = None, shift: ShiftService | None = None,
            kassa: bool = False) -> Workstation:
    """Рабочее место на станции с имитаторами; `shift` — служба смены, `kassa` — эмулятор кассы. Закрывается сам."""
    cfg = cfg or make_config()
    svc = None
    if kassa:
        svc = KassaService(EmulKassa(), status_every=3600)
        svc.start()
        case.addCleanup(svc.stop)
    st = Station(cfg, journal)
    st.poll_once()                          # пистолеты на связи
    w = Workstation(st, cfg, journal, kassa=svc, shift=shift)
    case.addCleanup(close_ws, w)
    w.resize(1280, 1024)
    w.show()
    settle(w)
    return w


def settle(w: Workstation, rounds: int = 3) -> None:
    """Дождаться операций (рабочий поток, касса) и обработать события окна."""
    for _ in range(rounds):
        w.wait_idle()
        if w.kassa is not None:
            w.kassa.wait_idle()
        app.processEvents()
    w.tick()


def open_shift(svc: ShiftService, by: str = "Иванов И. И."):
    return svc.sj.open(by, "", "2026-10-25T08:00:00")


def close_shift(svc: ShiftService) -> None:
    sh = svc.sj.current()
    svc.sj.close(sh.id, sh.opened_by, sh.opened_inn, "2026-10-25T20:00:00", True, None)


def add_unpaid(journal: Journal, st: Station, pump: int = 1, amount: str = "615.00"):
    """Строка постоплаты «ждёт оплаты» (paid = '0') на посту."""
    nz = next(n for n in st.nozzles if n.pump == pump)
    order = Order(PresetKind.VOLUME, D("10.00"), D("61.50"), postpay=True, payment="наличные")
    return journal.add(nz, order, FillResult(D("10.00"), D(amount), D("61.50")))


class ShiftClosedUi(unittest.TestCase):
    def setUp(self):
        self.journal = new_journal()
        self.svc = ShiftService(self.journal)

    def test_closed_shift_greys_panel(self):
        w = make_ws(self, self.journal, shift=self.svc)             # смена не открыта
        w.select(1)
        p = w.panel
        for b in (p.btn_order, p.btn_reorder, p.btn_start, p.btn_resume, p.btn_move):
            self.assertIs(b.isEnabled(), False, b.text())
            self.assertEqual(b.toolTip(), SHIFT_CLOSED_TEXT, b.text())
        self.assertIs(p.btn_stop.isEnabled(), True)
        self.assertIs(p.btn_stop_all.isEnabled(), True)
        self.assertIs(p.btn_cancel_order.isEnabled(), False)        # заказа нет
        open_shift(self.svc)
        w.refresh()
        self.assertIs(p.btn_order.isEnabled(), True)
        self.assertEqual(p.btn_order.toolTip(), "")

    def test_station_refuses_when_shift_closed_after_dialog(self):
        open_shift(self.svc)
        w = make_ws(self, self.journal, shift=self.svc)
        w.open_order(1)
        w.basis_dialog.accept()
        self.assertIsNotNone(w.order_dialog)
        draft = w.order_dialog.draft
        draft.select_fuel(next(iter(w.order_dialog.fuel_buttons)))
        for ch in "10":
            draft.type_key(ch)
        draft.set_no_change()
        self.assertEqual(draft.error(), "")
        close_shift(self.svc)                                       # смену закрыли, пока окно заказа открыто
        w.order_dialog.try_accept()
        settle(w)
        texts = {m.key: m.text for m in w.board.active(w.clock())}
        self.assertIn(SHIFT_CLOSED_TEXT, texts.get("op:1", ""))
        self.assertTrue(all(n.order is None for n in w.station.nozzles))

    def test_gate_does_not_raise(self):
        w = make_ws(self, self.journal, shift=self.svc)
        self.svc.sj.current = None                                  # служба сломана: исключение не уходит наружу
        self.assertIs(w.station.sales_open(), False)


class ShiftCloseBlockers(unittest.TestCase):
    def test_shift_close_blocked_by_unpaid(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        journal = new_journal()
        cfg = make_config()
        menu = MainMenu(Station(cfg, journal), cfg, journal, Path(tmp.name) / "config.json")
        self.addCleanup(menu.deleteLater)
        self.addCleanup(menu.close)
        self.addCleanup(menu.gauges.stop)
        self.assertNotIn("ТРК 2 — не оплачена постоплата", menu._apply_blockers())
        add_unpaid(journal, menu.station, 2)
        self.assertIn("ТРК 2 — не оплачена постоплата", menu._apply_blockers())


class MoveUi(unittest.TestCase):
    def setUp(self):
        self.journal = new_journal()
        self.w = make_ws(self, self.journal)
        self.st = self.w.station
        self.addCleanup(self.close_dialog)                         # открытое окно — модальное для всего процесса

    def close_dialog(self):
        if self.w.move_dialog is not None:
            self.w.move_dialog.reject()

    def nz(self, pump: int, number: int = 1):
        return next(n for n in self.st.nozzles if n.pump == pump and n.number == number)

    def hold(self, pump: int = 1, number: int = 1):
        self.st.preset(self.nz(pump, number), PresetKind.MONEY, D(500))

    def open_dialog(self):
        self.w.select(1)
        self.w.panel.btn_move.click()
        self.assertIsNotNone(self.w.move_dialog)
        return self.w.move_dialog

    def test_move_button_state(self):
        self.w.select(1)
        p = self.w.panel
        self.assertIs(p.btn_move.isEnabled(), False)                # заказа нет
        self.hold()
        self.w.refresh()
        self.assertIs(p.btn_move.isEnabled(), True)
        self.assertEqual(p.btn_move.toolTip(), "")
        self.st.allow(self.nz(1))                                   # доза ушла на колонку
        self.w.refresh()
        self.assertIs(p.btn_move.isEnabled(), False)
        self.assertEqual(p.btn_move.toolTip(), MOVE_SENT_TIP)

    def test_move_button_state_auto(self):
        self.st.start_mode = "auto"
        self.hold()
        self.w.select(1)
        self.assertIs(self.w.panel.btn_move.isEnabled(), False)
        self.assertEqual(self.w.panel.btn_move.toolTip(), MOVE_SENT_TIP)

    def test_move_dialog_reasons(self):
        self.hold(1)
        self.hold(2, 1)                                             # на ТРК 2 уже есть заказ
        self.w.refresh()
        dlg = self.open_dialog()
        b2, b3 = dlg.pump_buttons[2], dlg.pump_buttons[3]
        self.assertNotIn(1, dlg.pump_buttons)
        self.assertIs(b2.isEnabled(), False)
        self.assertIs(b3.isEnabled(), False)
        self.assertIn("есть заказ", b2.text())
        self.assertIn("нет АИ-92", b3.text())
        dlg.reject()
        self.st.cancel(self.nz(2), False, False)
        settle(self.w)
        dlg = self.open_dialog()
        self.assertIs(dlg.pump_buttons[2].isEnabled(), True)
        self.assertEqual(dlg.pump_buttons[2].text(), "ТРК 2")

    def test_move_dialog_unpaid_target(self):
        self.hold(1)
        add_unpaid(self.journal, self.st, 2)
        dlg = self.open_dialog()
        self.assertIs(dlg.pump_buttons[2].isEnabled(), False)
        self.assertIn("ждёт оплаты", dlg.pump_buttons[2].text())

    def test_move_flow(self):
        self.hold()
        self.w.select(1)
        self.w.panel.btn_move.click()
        self.w.move_dialog.pump_buttons[2].click()
        self.assertIsNone(self.w.move_dialog)
        settle(self.w)
        self.assertIsNone(self.nz(1).order)
        self.assertIsNotNone(self.nz(2).order)
        self.assertEqual(self.w.selected, 2)
        texts = [m.text for m in self.w.board.history()]
        self.assertEqual(texts.count("Заказ перенесён с ТРК 1 на ТРК 2"), 1)

    def test_move_dialog_nozzle_step(self):
        self.hold()
        n2a, n2b = self.nz(2, 1), self.nz(2, 2)
        self.st.move_check = lambda src, pump: ("", [n2a, n2b]) if pump == 2 else ("нет", [])
        dlg = self.open_dialog()
        dlg.pump_buttons[2].click()
        self.assertIsNone(dlg.chosen)
        self.assertEqual(sorted(dlg.nozzle_buttons), [1, 2])
        self.assertEqual(dlg.nozzle_buttons[2].text(), "пист. 2")
        dlg.nozzle_buttons[2].click()
        self.assertEqual(dlg.chosen, (2, 2))

    def test_move_dialog_esc_cancels(self):
        self.hold()
        dlg = self.open_dialog()
        dlg.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        self.assertIsNone(self.w.move_dialog)
        self.assertIsNone(dlg.chosen)
        self.assertIsNotNone(self.nz(1).order)

    def test_shift_f1_opens_move(self):
        self.hold()
        self.w.select(1)
        self.w.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_F1, Qt.ShiftModifier))
        self.assertIsNotNone(self.w.move_dialog)


def postpay_config() -> dict:
    """Демо-станция с кассой-эмулятором; «наличные» — с постоплатой, «банковская карта» — безнал с постоплатой."""
    cfg = migrate(default_config())[0]
    cfg["legal_entities"] = [{"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}]
    cfg["kassa"] = {"driver": "emul", "legal_entity": 1, "status_every": 3600}
    cfg.setdefault("workstation", {})["cashier"] = "Иванов И. И."
    cfg["payments"]["наличные"]["postpay"] = True
    cfg["payments"]["банковская карта"]["kind"] = "cashless"
    cfg["payments"]["банковская карта"]["postpay"] = True
    return runtime(cfg)


class PostpayUi(unittest.TestCase):
    def setUp(self):
        self.journal = new_journal()
        self.w = make_ws(self, self.journal, postpay_config(), kassa=True)
        self.st = self.w.station
        self.addCleanup(self.close_dialogs)

    def close_dialogs(self):
        for name in ("settle_dialog", "order_dialog", "basis_dialog"):
            dlg = getattr(self.w, name)
            if dlg is not None:
                dlg.reject()

    def order_dialog(self, basis: str):
        self.w.select(1)
        self.w.open_order(1)
        self.w.basis_dialog._opened_at -= 1.0                       # защита от щелчка сразу после открытия
        self.w.basis_dialog.buttons[basis].click()
        self.assertIsNotNone(self.w.order_dialog)
        return self.w.order_dialog

    def test_postpay_button_and_warning(self):
        dlg = self.order_dialog("наличные")
        self.assertIs(dlg.btn_postpay.isHidden(), False)
        self.assertIs(dlg.field_accepted.isHidden(), False)
        self.assertIs(dlg.postpay_warning.isHidden(), True)
        dlg.btn_postpay.click()
        self.assertIs(dlg.draft.postpay, True)
        self.assertIs(dlg.field_accepted.isHidden(), True)
        self.assertIs(dlg.accepted_caption.isHidden(), True)
        self.assertIs(dlg.acc_row.isHidden(), True)
        self.assertIs(dlg.change_label.isHidden(), True)
        self.assertIs(dlg.postpay_warning.isHidden(), False)
        self.assertEqual(dlg.postpay_warning.text(),
                         "При неоплате платит оператор. Лучше — «Полный бак» с залогом")
        dlg.btn_postpay.click()                                     # повторное нажатие — обратно
        self.assertIs(dlg.field_accepted.isHidden(), False)
        self.assertIs(dlg.postpay_warning.isHidden(), True)

    def test_no_postpay_button_without_flag(self):
        cfg = postpay_config()
        cfg["payments"]["банковская карта"]["postpay"] = False
        w = make_ws(self, new_journal(), cfg)
        self.addCleanup(lambda: w.order_dialog is not None and w.order_dialog.reject())
        w.select(1)
        w.open_order(1)
        w.basis_dialog._opened_at -= 1.0
        w.basis_dialog.buttons["банковская карта"].click()
        self.assertIs(w.order_dialog.btn_postpay.isHidden(), True)

    def run_postpay_fill(self, pump: int = 1, basis: str = "наличные") -> dict:
        dlg = self.order_dialog(basis)
        dlg.btn_postpay.click()
        dlg.draft.select_fuel("АИ-92")
        dlg.draft.set_quick(5)
        dlg.draft.unit = type(dlg.draft.unit)("liters")
        dlg.try_accept()
        settle(self.w)
        nz = next(n for n in self.st.nozzles if n.pump == pump and n.fuel == "АИ-92")
        self.assertIsNotNone(nz.order)
        self.assertIs(nz.order.postpay, True)
        self.st.allow(nz)
        nz.line.emulator.lift(nz.addr)
        for i in range(120):
            self.st.poll_once()
            if i == 50:
                nz.line.emulator.hang(nz.addr)
            if self.journal.unpaid(pump) is not None:
                break
            time.sleep(0.1)
        settle(self.w)
        row = self.journal.unpaid(pump)
        self.assertIsNotNone(row)
        return row

    def receipts_of(self, fill_id: int) -> list[dict]:
        return self.w.receipts.journal._rows("SELECT * FROM receipts WHERE fill_id = ?", (fill_id,))

    def settle_with(self, accept_cash: bool = True, basis: str | None = None):
        self.w.select(1)
        self.w.panel.btn_settle.click()
        dlg = self.w.settle_dialog
        self.assertIsNotNone(dlg)
        if basis is not None:
            dlg.basis_buttons[basis].click()
        if accept_cash:
            dlg.accepted_buttons[0].click()                         # быстрая сумма 1000
        return dlg

    def test_postpay_flow(self):
        row = self.run_postpay_fill()
        self.w.select(1)
        view = self.w.posts.view_of(1)
        amount = Decimal(str(row["amount"]))
        self.assertIs(view.unpaid, True)
        self.assertTrue(view.problem.startswith(f"Ждёт оплаты · {fmt_money(amount)} ₽"))
        p = self.w.panel
        self.assertIs(p.btn_settle.isHidden(), False)
        self.assertIs(p.btn_order.isHidden(), True)
        self.assertIn("ждёт оплаты", p.header.text())
        dlg = self.settle_with()
        dlg.btn_pay.click()
        settle(self.w)
        self.assertIsNone(self.w.settle_dialog)
        self.assertIsNone(self.journal.unpaid(1))
        recs = self.receipts_of(row["id"])
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["payment"], "наличные")
        self.assertIs(p.btn_order.isHidden(), False)
        self.assertIs(p.btn_settle.isHidden(), True)

    def test_settle_change_basis(self):
        row = self.run_postpay_fill()
        dlg = self.settle_with(accept_cash=False, basis="банковская карта")
        self.assertIs(dlg.btn_pay.isEnabled(), True)                # безнал: «Принято» не нужно
        self.assertIs(dlg.cash_box.isHidden(), True)
        dlg.btn_pay.click()
        settle(self.w)
        paid = self.journal.recent(5)[0]
        self.assertEqual(paid["payment"], "банковская карта")
        recs = self.receipts_of(row["id"])
        self.assertEqual(len(recs), 1)
        self.assertEqual([x.kind for x in recs[0]["receipt"].payments], ["cashless"])

    def test_settle_twice_one_receipt(self):
        row = self.run_postpay_fill()
        dlg = self.settle_with()
        dlg.btn_pay.click()
        dlg.btn_pay.click()                                         # второй щелчок / Enter по уже закрытому окну
        self.w._settle_finished(dlg, QDialog.Accepted)
        settle(self.w)
        self.assertEqual(len(self.receipts_of(row["id"])), 1)
        self.assertIsNone(self.journal.unpaid(1))

    def test_settle_second_window_does_nothing(self):
        row = self.run_postpay_fill()
        dlg = self.settle_with()
        stale = Decimal(str(row["amount"]))
        self.assertIsNotNone(self.journal.settle(row["id"], "наличные", stale))   # уже оплатили в другом месте
        dlg.btn_pay.click()
        settle(self.w)
        self.assertEqual(self.receipts_of(row["id"]), [])           # чек строит только тот, кто оплатил

    def test_settle_cash_accepted_reaches_journal_and_receipt(self):
        """«Принято» из окна «Расчёт» — Decimal в журнале (раньше уходил QDialog.accepted — чек падал);
        чек по факту: наличными — сумма налива, без принятого и сдачи."""
        row = self.run_postpay_fill()
        dlg = self.settle_with()                                    # быстрая сумма 1000
        self.assertEqual(dlg.accepted_cash, D("1000.00"))
        dlg.btn_pay.click()
        settle(self.w)
        paid = next(r for r in self.journal.recent(5) if r["id"] == row["id"])
        self.assertEqual(paid["accepted"], "1000.00")
        recs = self.receipts_of(row["id"])
        self.assertEqual(len(recs), 1)
        self.assertEqual([(p.kind, p.amount) for p in recs[0]["receipt"].payments],
                         [("cash", D(paid["amount"]))])

    def test_settle_accepted_less_disabled(self):
        self.run_postpay_fill()
        dlg = self.settle_with(accept_cash=False)
        self.assertIs(dlg.btn_pay.isEnabled(), False)               # наличные: «Принято» не введено
        dlg.type_key("1")
        self.assertIs(dlg.btn_pay.isEnabled(), False)               # 1 ₽ меньше суммы
        dlg.accepted_buttons[0].click()
        self.assertIs(dlg.btn_pay.isEnabled(), True)
        dlg.btn_no_change.click()
        self.assertIs(dlg.btn_pay.isEnabled(), True)
        dlg.btn_close.click()
        self.assertIsNone(self.w.settle_dialog)
        self.assertIsNotNone(self.journal.unpaid(1))

    def test_unpaid_after_restart(self):
        add_unpaid(self.journal, self.st, 2)
        self.w.refresh()
        self.assertIs(self.w.posts.view_of(2).unpaid, True)
        w2 = make_ws(self, self.journal, postpay_config())
        self.assertIs(w2.posts.view_of(2).unpaid, True)
        self.assertTrue(w2.posts.view_of(2).problem.startswith("Ждёт оплаты · 615,00 ₽"))

    def test_enter_on_unpaid_opens_settle(self):
        add_unpaid(self.journal, self.st, 1)
        self.w.select(1)
        self.w.refresh()
        self.w.open_order(1)
        self.assertIsNone(self.w.basis_dialog)
        self.assertIsNotNone(self.w.settle_dialog)
        self.w.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))   # окно глотает клавиши
        self.assertIsNotNone(self.w.settle_dialog)


CARD = "банковская карта"


class RefundUi(unittest.TestCase):
    def setUp(self):
        self.journal = new_journal()
        self.cfg = postpay_config()
        self.w = make_ws(self, self.journal, self.cfg)
        self.st = self.w.station

    def fill(self, payment: str, volume: str = "6", amount: str = "369.00", pump: int = 1,
             under: bool = True) -> dict:
        """Налив с недоливом (заказ 10 л по 61,50 — внесено 615,00) и событие `fill` рабочему месту."""
        nz = next(n for n in self.st.nozzles if n.pump == pump)
        order = Order(PresetKind.VOLUME, D("10.00"), D("61.50"), prepaid=D("615.00"), payment=payment)
        row = self.journal.add(nz, order, FillResult(D(volume), D(amount), D("61.50")), underfilled=under)
        self.w.events.emit("fill", (nz, row))
        settle(self.w)
        return row

    def board_texts(self) -> dict:
        return {m.key: m.text for m in self.w.board.active(self.w.clock())}

    def refund_keys(self) -> list:
        return sorted(k for k in self.board_texts() if k.startswith("refund:"))

    def test_cash_refund_line(self):
        self.fill("наличные")
        self.w.select(1)
        self.w.panel.refresh_last()
        self.assertIn(f"Возврат клиенту {fmt_money(D('246.00'))} ₽", self.w.panel.last.text())
        self.assertEqual(self.refund_keys(), [])

    def test_card_refund_line_without_button(self):
        """Безнал: в «Последней продаже» — «Возврат клиенту N ₽»; ни кнопки «Возврат сделан», ни красного напоминания."""
        self.fill(CARD)
        self.w.select(1)
        self.assertIn("Возврат клиенту 246,00 ₽", self.w.panel.last.text())
        self.assertFalse(hasattr(self.w.panel, "btn_refund_done"))
        self.assertEqual(self.refund_keys(), [])

    def test_penny_remainder_of_money_dose_is_not_refund(self):
        """100 ₽ при 61,50: колонка отпустила 1,62 л = 99,63 ₽ — станция считает продажу полной, возврата нет."""
        for payment in ("наличные", CARD):
            with self.subTest(payment=payment):
                nz = next(n for n in self.st.nozzles if n.pump == 1)
                order = Order(PresetKind.MONEY, D("100"), D("61.50"), prepaid=D("100"), payment=payment)
                row = self.journal.add(nz, order, FillResult(D("1.62"), D("99.63"), D("61.50")))     # без признака
                self.assertEqual(row["refund"], "0.37")
                self.w.events.emit("fill", (nz, row))
                settle(self.w)
                self.w.select(1)
                self.w.refresh()
                self.assertEqual(self.refund_keys(), [])
                self.assertNotIn("Возврат", self.w.panel.last.text())
                self.assertIs(self.w.panel.btn_reorder.isEnabled(), False)


class ReorderUi(unittest.TestCase):
    """«Повторить заказ»: после закрытого недолива — окно заказа на остаток."""

    setUp = RefundUi.setUp
    fill = RefundUi.fill

    def close_dialog(self):
        dlg = self.w.order_dialog
        if dlg is not None:
            self.addCleanup(dlg.reject)
        return dlg

    def test_reorder_button_and_dialog(self):
        row = self.fill("наличные", volume="6.5", amount="399.75")
        self.w.select(1)
        self.w.refresh()
        btn = self.w.panel.btn_reorder
        self.assertIs(btn.isEnabled(), True)
        btn.click()
        dlg = self.close_dialog()
        self.assertIsNone(self.w.basis_dialog)
        self.assertIsNotNone(dlg)
        self.assertEqual(dlg.draft.basis.name, row["payment"])
        self.assertEqual(dlg.draft.fuel, row["fuel"])
        self.assertEqual(dlg.draft.unit.value, "liters")
        self.assertEqual(dlg.draft.text, "3,5")
        self.assertEqual(dlg.field_order.text(), "3,5")

    def test_reorder_disabled_while_waiting_receipt(self):
        self.fill("наличные", volume="6.5", amount="399.75")
        self.w.select(1)
        self.w.refresh()
        v = self.w.posts.view_of(1)
        v.receipt_wait = True
        self.w.panel.update_for(1, v)
        self.assertIs(self.w.panel.btn_reorder.isEnabled(), False)

    def test_reorder_disabled_for_full_sale_and_unpaid(self):
        nz = next(n for n in self.st.nozzles if n.pump == 1)
        order = Order(PresetKind.VOLUME, D("10.00"), D("61.50"), prepaid=D("615.00"), payment="наличные")
        self.journal.add(nz, order, FillResult(D("10.00"), D("615.00"), D("61.50")))
        self.w.select(1)
        self.w.refresh()
        self.assertIs(self.w.panel.btn_reorder.isEnabled(), False)
        add_unpaid(self.journal, self.st, 1)
        self.w.panel.mark_last_stale()
        self.w.refresh()
        self.assertIs(self.w.panel.btn_reorder.isEnabled(), False)



class AwaitReceiptUi(unittest.TestCase):
    """Недолив: пост ждёт оператора — «Чек» / «Без чека» прямо на посту, «Долив» и «Отменить заказ» остаются."""

    def setUp(self):
        self.journal = new_journal()
        cfg = migrate(default_config())[0]
        cfg["legal_entities"] = [{"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}]
        cfg["kassa"] = {"driver": "emul", "legal_entity": 1, "status_every": 3600}
        cfg.setdefault("workstation", {})["cashier"] = "Иванов И. И."
        cfg["workstation"]["start_mode"] = "auto"
        cfg["payments"]["банковская карта"].update(kind="cashless", close_confirm="underfill", allow_no_receipt=True)
        self.cfg = runtime(cfg)
        self.t = 0.0
        self.svc = KassaService(EmulKassa(), status_every=3600)
        self.svc.start()
        self.addCleanup(self.svc.stop)
        self.st = Station(self.cfg, self.journal, clock=lambda: self.t)
        self.st.poll_once()
        self.w = Workstation(self.st, self.cfg, self.journal, clock=lambda: self.t, kassa=self.svc)
        self.addCleanup(close_ws, self.w)
        self.w.resize(1280, 1024)
        self.w.show()
        settle(self.w)

    def run_poll(self, seconds: float) -> None:
        for _ in range(int(seconds / 0.5)):
            self.t += 0.5
            self.st.poll_once()

    def underfill(self, payment: str = "наличные", mode: str | None = None):
        """Заказ 20 л, налито немного, кран повешен: пост ждёт оператора (фиолетовый)."""
        if mode:
            self.st.payments[payment]["close_confirm"] = mode
        nz = self.st.find(1, 1)
        emu = nz.line.emulator
        self.st.preset(nz, PresetKind.VOLUME, D("20"), prepaid=D("20") * nz.price, payment=payment)
        emu.lift(nz.addr)
        self.run_poll(4)
        emu.hang(nz.addr)
        self.run_poll(2)
        self.w.select(1)
        settle(self.w)
        return nz

    def board_texts(self) -> dict:
        return {m.key: m.text for m in self.w.board.active(self.w.clock())}

    def refund_keys(self) -> list:
        return [k for k in self.board_texts() if k.startswith("refund:")]

    def receipts(self) -> list:
        return self.w.receipts.journal.since("2000-01-01")

    def auto_close(self, payment: str):
        """Недолив со сроком 30 с: оператор ничего не нажал, продажу закрыла программа."""
        self.st.payments[payment]["close_timeout"] = 30
        nz = self.underfill(payment)
        self.assertTrue(nz.awaiting)
        self.w.tick()
        view = next(v for v in self.w._views() if v.pump == 1)
        self.assertIn(f"закроется через {nz.close_left} с", view.problem)
        self.run_poll(32)
        settle(self.w)
        self.w.tick()
        self.assertIsNone(nz.order)
        return self.journal.recent()[0]

    def test_auto_close_card(self):
        """Чек печатается без выбора «Чек» / «Без чека», возврат не отмечен сделанным, оператору — красное."""
        row = self.auto_close(CARD)
        self.assertEqual((row["auto_closed"], row["refund_done"] or ""), ("1", ""))
        self.assertEqual([r["state"] for r in self.receipts()], ["printed"])
        self.assertIsNone(self.w.receipts.waiting(1))
        from azsfront.ui.postmodel import fmt_money
        refund = fmt_money(D(row["refund"]))
        self.assertEqual(self.board_texts()["emergency:1"],
                         f"ТРК 1: недолив закрыт автоматически — верните клиенту {refund} ₽")
        self.assertIn(f"Возврат клиенту {refund} ₽ · закрыто автоматически", self.w.panel.last.text())
        self.assertIs(self.w.panel.btn_order.isHidden(), False)
        self.t += 61
        self.w.tick()
        self.assertNotIn("emergency:1", self.board_texts())

    def test_auto_close_message_gone_with_new_order(self):
        self.auto_close("наличные")
        self.assertIn("emergency:1", self.board_texts())
        self.st.preset(self.st.find(1, 1), PresetKind.VOLUME, D("5"), payment="наличные")
        settle(self.w)
        self.assertNotIn("emergency:1", self.board_texts())

    def test_auto_close_hidden_basis_is_silent(self):
        next(b for b in self.w.bases if b.name == CARD).hidden = True
        self.auto_close(CARD)
        self.assertNotIn("emergency:1", self.board_texts())

    def test_operator_close_has_no_auto_message(self):
        self.st.payments[CARD]["close_timeout"] = 30
        self.underfill(CARD)
        self.w.panel.btn_receipt.click()
        settle(self.w)
        self.assertNotIn("emergency:1", self.board_texts())
        row = self.journal.recent()[0]
        self.assertEqual(row["auto_closed"], "")
        self.assertTrue(row["refund_done"])

    def test_cash_buttons(self):
        nz = self.underfill("наличные")
        self.assertTrue(nz.awaiting)
        pn = self.w.panel
        self.assertIs(pn.btn_receipt.isHidden(), False)
        self.assertIs(pn.btn_no_receipt.isHidden(), True)           # у наличных нет allow_no_receipt
        self.assertEqual(pn.btn_receipt.text(), "Чек")              # наличные: возврат — сдачей, не на карту
        self.assertIs(pn.btn_order.isHidden(), True)
        self.assertIs(pn.btn_resume.isEnabled(), True)
        self.assertIs(pn.btn_cancel_order.isEnabled(), True)

    def test_card_has_no_receipt_button(self):
        nz = self.underfill(CARD)
        pn = self.w.panel
        self.assertIs(pn.btn_receipt.isHidden(), False)
        self.assertIs(pn.btn_no_receipt.isHidden(), False)
        from azsfront.ui.postmodel import fmt_money, underfill_refund
        refund = underfill_refund(nz)
        self.assertGreater(refund, 0)
        self.assertEqual(pn.btn_receipt.text(), f"Чек, возврат {fmt_money(refund)} ₽")    # безнал: сумма на карту

    def test_buttons_hidden_without_awaiting(self):
        self.w.select(1)
        settle(self.w)
        pn = self.w.panel
        self.assertIs(pn.btn_receipt.isHidden(), True)
        self.assertIs(pn.btn_no_receipt.isHidden(), True)
        self.assertIs(pn.btn_order.isHidden(), False)

    def test_receipt_closes_sale_and_prints(self):
        nz = self.underfill("наличные")
        self.w.panel.btn_receipt.click()
        settle(self.w)
        self.assertIsNone(nz.order)
        self.assertFalse(nz.awaiting)
        self.assertEqual(len([r for r in self.journal.recent() if r["pump"] == 1]), 1)
        self.assertEqual([r["state"] for r in self.receipts()], ["printed"])
        self.assertIsNone(self.w.receipts.waiting(1))
        self.assertIs(self.w.panel.btn_receipt.isHidden(), True)

    def test_card_receipt_picks_print(self):
        self.underfill(CARD)
        self.w.panel.btn_receipt.click()
        settle(self.w)
        self.assertEqual([r["state"] for r in self.receipts()], ["printed"])
        self.assertIsNone(self.w.receipts.waiting(1))

    def test_no_receipt_closes_without_receipt(self):
        nz = self.underfill(CARD)
        self.w.panel.btn_no_receipt.click()
        settle(self.w)
        self.assertIsNone(nz.order)
        self.assertEqual([r["state"] for r in self.receipts()], ["no_receipt"])

    def test_card_underfill_receipt_marks_refund_done(self):
        self.underfill(CARD)
        self.w.panel.btn_receipt.click()
        settle(self.w)
        row = next(r for r in self.journal.recent() if r["pump"] == 1)
        self.assertEqual(row["underfilled"], "1")
        self.assertTrue(row["refund_done"])
        self.assertEqual(self.refund_keys(), [])

    def test_card_underfill_no_receipt_marks_refund_done(self):
        self.underfill(CARD)
        self.w.panel.btn_no_receipt.click()
        settle(self.w)
        row = next(r for r in self.journal.recent() if r["pump"] == 1)
        self.assertTrue(row["refund_done"])
        self.assertEqual(self.refund_keys(), [])

    def test_card_underfill_closed_by_cancel_not_marked(self):
        """«Отменить заказ» — не «Чек»: в журнале возврат не отмечен."""
        self.underfill(CARD)
        self.w.panel.btn_cancel_order.click()
        settle(self.w)
        row = next(r for r in self.journal.recent() if r["pump"] == 1)
        self.assertFalse(row["refund_done"])
        self.assertEqual(self.refund_keys(), [])

    def test_card_underfill_waits_even_in_never_mode(self):
        """Безнал с недоливом ждёт «Чек, возврат N ₽» и при режиме «never» — как наличные."""
        nz = self.underfill(CARD, mode="never")
        self.assertTrue(nz.awaiting)
        self.assertIs(self.w.panel.btn_order.isHidden(), True)
        self.assertTrue(self.w.panel.btn_receipt.text().startswith("Чек, возврат "))
        self.assertEqual([r for r in self.journal.recent() if r["pump"] == 1], [])

    def test_enter_is_receipt(self):
        nz = self.underfill("наличные")
        self.w.open_order(1)
        settle(self.w)
        self.assertIsNone(self.w.order_dialog)
        self.assertIsNone(nz.order)
        self.assertEqual(len(self.receipts()), 1)

    def test_tile_text_starts_with_refund(self):
        self.underfill("наличные")
        v = self.w.posts.view_of(1)
        self.assertTrue(v.problem.startswith("вернуть клиенту "), v.problem)
        self.assertIn(" ₽ · недолив ", v.problem)
        self.assertTrue(v.problem.endswith(" л"))

    def test_pick_not_consumed_by_other_nozzle_fill(self):
        nz = self.underfill(CARD)
        other = self.st.find(1, 2)
        self.w._picks[1] = (nz, "receipt")
        order = Order(PresetKind.VOLUME, D("10.00"), D("61.50"), prepaid=D("615.00"), payment=CARD)
        row = self.journal.add(other, order, FillResult(D("6"), D("369.00"), D("61.50")), underfilled=True)
        self.w.events.emit("fill", (other, row))
        settle(self.w)
        self.assertFalse(next(r for r in self.journal.recent() if r["id"] == row["id"])["refund_done"])
        self.assertEqual([r["state"] for r in self.receipts() if r["fill_id"] == row["id"]], ["choice"])
        self.assertEqual(self.w._picks[1], (nz, "receipt"))

    def test_pick_dropped_when_close_emits_nothing(self):
        nz = self.underfill(CARD)
        self.st.cancel = lambda n, *a, **k: None          # ранний выход: событий нет
        self.w.panel.btn_receipt.click()
        settle(self.w)
        self.assertEqual(self.w._picks, {})
        self.st.__dict__.pop("cancel")
        self.w.panel.btn_cancel_order.click()             # закрыли без «Чек»: возврат не отмечен
        settle(self.w)
        row = next(r for r in self.journal.recent() if r["pump"] == 1)
        self.assertFalse(row["refund_done"])


if __name__ == "__main__":
    unittest.main()
