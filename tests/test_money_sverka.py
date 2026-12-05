"""Сверка денег продажи: одно и то же число на кнопке «Чек, возврат N ₽», в подсказке поста, в сообщении, в журнале,
в «Повторить заказ» и в чеке. Таблица сценариев: нал / безнал × рубли / литры / полный бак × со скидкой / без ×
обычное закрытие недолива / АЗТ, режим confirm_first (pending_fill); отдельно аварийный сброс и Искра после «Сброса».
Чек — по факту: на сколько заправился, без принятого и сдачи.

Здесь не проверяется «правильная» сумма — только то, что все места показывают одну и ту же."""

import sys
import unittest
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.discounts.calc import quote  # noqa: E402
from azsfront.discounts.model import Discount, Step  # noqa: E402
from azsfront.kassa.fuel import FuelReceipts  # noqa: E402
from azsfront.kassa.journal import ReceiptJournal  # noqa: E402
from azsfront.messages import MessageBoard, check_station  # noqa: E402
from azsfront.protocols.common import FillResult, PresetKind, State, money  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.ui.emergencydialog import EmergencyDraft  # noqa: E402
from azsfront.ui.orderlogic import Unit, reorder_from  # noqa: E402
from azsfront.ui.postmodel import fmt_liters, fmt_money, post_view, underfill_calc, underfill_refund  # noqa: E402

D = Decimal
CASH, CARD = "наличные", "банковская карта"
DISCOUNTS = [Discount(1, "Зелёные 80 к", True, (Step("*", D("0"), "rub", D("0.80")),)),
             Discount(2, "От 20 л", True, (Step("*", D("20"), "rub", D("1.00")),))]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def run(st, clock, seconds, step=0.5):
    t = 0.0
    while t < seconds:
        clock.t += step
        st.poll_once()
        t += step


def receipts_config(cfg: dict) -> dict:
    c = dict(cfg)
    c["legal_entities"] = [{"code": 1, "name": "ООО «Ромашка»", "inn": "7400000000", "tax_system": "ОСН"}]
    c["kassa"] = {"driver": "emul", "legal_entity": 1}
    c.setdefault("workstation", {})["cashier"] = "Иванов И. И."
    return c


@dataclass
class Case:
    name: str
    payment: str
    kind: PresetKind
    value: str                  # рубли или литры заказа; у полного бака за наличные — принятая сумма
    liters: str                 # сколько налить до того, как клиент повесит кран
    discount: bool = False
    full: bool = False          # полный бак: скидка как у полного бака
    accepted: str | None = None
    pump: tuple[int, int] = (1, 1)
    confirm_first: bool = False  # АЗТ, режим confirm_first: итоги в pending_fill


CASES = [
    Case("нал, рубли", CASH, PresetKind.MONEY, "2000", "25"),
    Case("нал, рубли, скидка", CASH, PresetKind.MONEY, "2000", "25", discount=True),
    Case("нал, рубли, скидка, порог не взят", CASH, PresetKind.MONEY, "2000", "12.5", discount=True),
    Case("нал, рубли, скидка, принято с запасом", CASH, PresetKind.MONEY, "1000", "7", discount=True, accepted="1500"),
    Case("нал, литры", CASH, PresetKind.VOLUME, "40", "25"),
    Case("нал, литры, скидка", CASH, PresetKind.VOLUME, "40", "25", discount=True),
    Case("нал, литры, скидка, принято с запасом", CASH, PresetKind.VOLUME, "30", "10", discount=True,
         accepted="5000"),
    Case("нал, полный бак, скидка", CASH, PresetKind.MONEY, "3000", "25", discount=True, full=True,
         accepted="3000"),
    Case("безнал, рубли", CARD, PresetKind.MONEY, "2000", "25"),
    Case("безнал, рубли, скидка", CARD, PresetKind.MONEY, "2000", "25", discount=True),
    Case("безнал, литры, скидка", CARD, PresetKind.VOLUME, "40", "25", discount=True),
    Case("АЗТ confirm_first, нал, рубли, скидка", CASH, PresetKind.MONEY, "2000", "25", discount=True, pump=(1, 2),
         confirm_first=True),
    Case("АЗТ confirm_first, безнал, литры", CARD, PresetKind.VOLUME, "40", "25", pump=(1, 2), confirm_first=True),
]


class Sverka(unittest.TestCase):
    def make(self, confirm_first=False):
        clock = Clock()
        cfg = migrate(default_config())[0]             # как у программы: виды оплаты с kind, close_confirm
        cfg["workstation"]["start_mode"] = "auto"
        if confirm_first:
            cfg["lines"][0]["topup_mode"] = "confirm_first"
        st = Station(runtime(cfg), Journal(":memory:"), clock=clock)
        self.addCleanup(st.journal.close)
        st.retry_pause = 0
        self.events = []
        st.on_event = lambda kind, data: self.events.append((kind, data))
        for line in st.lines:
            line.open()
        st.poll_once()
        return st, clock, cfg

    def fill_rows(self):
        return [d[1] for k, d in self.events if k == "fill"]

    def preset(self, st, nz, c: Case):
        value = D(c.value)
        p = None
        if c.discount:
            kind = PresetKind.FULL if c.full else c.kind
            p = quote(DISCOUNTS, nz.fuel, nz.price, kind, D(0) if c.full else value)
            p = p.on_step(getattr(nz.line.driver, "price_decimals", None)) if p is not None else None
        accepted = D(c.accepted) if c.accepted else (value if c.payment == CASH and c.kind == PresetKind.MONEY
                                                     else None)
        return st.preset(nz, c.kind, value, None, c.payment, accepted, False, pricing=p)

    def pour(self, st, clock, nz, liters):
        emu = nz.line.emulator
        m = emu.nozzles[nz.addr]
        m.flow = D("1")
        emu.lift(nz.addr)
        run(st, clock, 2)
        clock.t += float(D(liters) - m.dispensed)
        emu.hang(nz.addr)
        run(st, clock, 2)

    def receipt(self, cfg, st, row, payment):
        rc = receipts_config(cfg)
        return FuelReceipts(rc, ReceiptJournal(st.journal), None).build(row, payment)

    def test_underfill_all_places_agree(self):
        for c in CASES:
            with self.subTest(c.name):
                self.check_case(c)

    def check_case(self, c: Case):
        st, clock, cfg = self.make(c.confirm_first)
        nz = st.find(*c.pump)
        if c.confirm_first:
            nz.line.emulator.topup_after_confirm = True
        order = self.preset(st, nz, c)
        self.pour(st, clock, nz, c.liters)
        self.assertTrue(nz.awaiting, "ждёт решения оператора (недолив)")
        if c.confirm_first:
            self.assertIsNotNone(nz.pending_fill)

        # до закрытия: кнопка, подсказка поста, сообщение
        short_l, button = underfill_calc(nz)
        self.assertEqual(underfill_refund(nz), button)
        view = post_view(nz.pump, [n for n in st.nozzles if n.pump == nz.pump], False, False, [])
        self.assertIn(f"вернуть клиенту {fmt_money(button)} ₽", view.problem)
        self.assertIn(f"недолив {fmt_liters(short_l)} л", view.problem)
        board = MessageBoard()
        check_station(board, st, datetime.now(), 0.0, 30)
        msg = next(m.text for m in board.active(0.0) if m.key == f"underfill:{nz.pump}")
        self.assertIn(f"{fmt_money(button)} ₽", msg)

        # закрытие: журнал
        if c.confirm_first:
            st.cancel(nz)
        else:
            st.finish(nz)
        rows = self.fill_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["underfilled"], "1")
        self.assertEqual(D(row["refund"]), button, "журнал «вернуть» = кнопка")
        self.assertEqual(st.journal.recent()[0]["refund"], row["refund"])

        # «Повторить заказ» — остаток: рубли = возврат, литры = недолитые литры кнопки
        again = reorder_from(row)
        self.assertIsNotNone(again)
        unit, text = again
        if c.kind == PresetKind.VOLUME:
            self.assertEqual(unit, Unit.LITERS)
            self.assertEqual(D(text.replace(",", ".")), short_l)
        else:
            self.assertEqual(unit, Unit.MONEY)
            self.assertEqual(D(text.replace(",", ".")), button)

        # чек по факту: сумма = журнал, оплата = сумма налива (без принятого и сдачи), и нал, и безнал
        r = self.receipt(cfg, st, row, c.payment)
        self.assertEqual(r.lines[0].amount, D(row["amount"]))
        self.assertEqual(r.lines[0].amount, money(D(row["amount"])))
        self.assertEqual([(p.kind, p.amount) for p in r.payments],
                         [("cash" if c.payment == CASH else "cashless", r.lines[0].amount)])

    def test_column_without_amount_and_price(self):
        """Колонка не сообщает сумму и цену в статусе: «вернуть» на кнопке — по цене заказа, как журнал."""
        st, clock, cfg = self.make()
        nz = st.find(1, 1)
        c = Case("", CASH, PresetKind.MONEY, "2000", "12.5", discount=True)    # порог «от 20 л» не взят
        order = self.preset(st, nz, c)
        self.assertLess(order.price, nz.price)
        self.pour(st, clock, nz, c.liters)
        self.assertTrue(nz.awaiting)
        volume = D(nz.status.volume)
        nz.status.amount = nz.status.price = None
        button = underfill_refund(nz)
        real = nz.line.driver.finish
        nz.line.driver.finish = lambda addr: (real(addr), FillResult(volume, D(0), D(0)))[1]
        st.finish(nz)
        self.assertEqual(D(self.fill_rows()[0]["refund"]), button)

    def test_emergency_all_places_agree(self):
        """Аварийный сброс: «вернуть» в окне сброса = cash_return = журнал."""
        for liters in ("9.30", "0", "16.26"):
            with self.subTest(liters=liters):
                st, clock, cfg = self.make()
                nz = st.find(1, 1)
                p = quote(DISCOUNTS, nz.fuel, nz.price, PresetKind.MONEY, D("1000"))
                st.preset(nz, PresetKind.MONEY, D("1000"), None, CASH, D("1000"), False, pricing=p)
                st.poll_once()
                self.assertEqual(nz.status.state, State.AUTHORIZED)
                for name in ("poll", "cancel", "stop", "totals"):
                    def dead(a, *rest):
                        raise OSError("порт не отвечает")
                    setattr(nz.line.driver, name, dead)
                st.poll_once()
                draft = EmergencyDraft(nz.order, nz.order.price or nz.price, st.emergency_prepaid(nz.order))
                for ch in liters.replace(".", ","):
                    draft.type_key(ch)
                row = st.emergency_close(nz, draft.volume(), draft.amount())
                self.assertEqual(row["cash_return"], draft.refund())
                self.assertEqual(D(row["refund"]), draft.refund())

    def test_iskra_reset_volume_agrees(self):
        """Искра после «Сброса»: журнал, «Повторить заказ» и чек — одно число."""
        st, clock, cfg = self.make()
        nz = st.find(3, 1)
        p = quote(DISCOUNTS, nz.fuel, nz.price, PresetKind.MONEY, D("2000"))
        order = st.preset(nz, PresetKind.MONEY, D("2000"), None, CASH, D("2000"), False, pricing=p)
        st.poll_once()
        nz.order.reset_volume = D("25.00")
        st.cancel(nz)
        row = self.fill_rows()[0]
        self.assertEqual(D(row["refund"]), order.prepaid - D(row["amount"]))
        self.assertEqual(reorder_from(row), (Unit.MONEY, row["refund"].rstrip("0").rstrip(".").replace(".", ",")))
        r = self.receipt(cfg, st, row, CASH)
        self.assertEqual(r.lines[0].amount, D(row["amount"]))
        self.assertEqual(r.payments[0].amount, r.lines[0].amount)


if __name__ == "__main__":
    unittest.main()
