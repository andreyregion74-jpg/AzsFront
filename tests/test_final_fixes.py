"""Правки финального ревью ветки popravki-upravleniya: Искра без заказа, «Сброс» без проверки, резервуары, кнопки."""

import os
import sys
import threading
import time
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind, ProtocolError, State  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

_journals: list = []


def _journal(path: str = ":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def make(mode="confirm"):
    clock = Clock()
    cfg = default_config()
    cfg["workstation"] = {"start_mode": mode}
    st = Station(cfg, _journal(), clock=clock)
    events = []
    st.on_event = lambda kind, data: events.append((kind, data))
    for line in st.lines:
        line.open()
    st.poll_once()
    return st, clock, events


def run(st, clock, seconds, step=0.5):
    t = 0.0
    while t < seconds:
        clock.advance(step)
        st.poll_once()
        t += step


class IskraStoppedWithoutOrder(unittest.TestCase):
    """Искра остановлена посреди налива, заказа в памяти нет (перезапуск программы): пост не застревает."""

    def test_station_cancel_journals_orderless_stopped_fill(self):
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 3)
        self.assertEqual(nz.status.state, State.FUELING)
        nz.order = None                                 # заказ потерян (перезапуск)
        st.stop_post(3)
        run(st, clock, 1)
        nz.line.emulator.hang(nz.addr)
        run(st, clock, 1)
        self.assertEqual(nz.status.state, State.STOPPED)    # опрос сам не закрывает: нет заказа, не FINISHED
        st.cancel(nz)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal("4.5"))
        self.assertEqual(rows[0]["payment"], "")
        run(st, clock, 1)
        self.assertEqual(nz.status.state, State.IDLE)
        st.unblock(3)
        st.preset(nz, PresetKind.VOLUME, Decimal(10))
        self.assertIsNotNone(nz.order)


class CancelAuthorizedVerified(unittest.TestCase):
    """«Отменить заказ» на отправленном неудержанном заказе — через _hold: «Сброс» проверяется суммарником."""

    def racy_cancel(self, nz, clock):
        emu, orig = nz.line.emulator, nz.line.driver.cancel

        def racy(addr):
            emu.lift(addr)                  # клиент снял кран после последнего опроса — пошёл налив
            clock.advance(2)
            return orig(addr)
        nz.line.driver.cancel = racy

    def test_iskra_race_journals_by_counter_on_first_press(self):
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        self.racy_cancel(nz, clock)
        st.cancel(nz)                                   # «Сброс» застал налив — продажа по суммарнику сразу
        self.assertIsNone(nz.order)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal("3.00"))
        self.assertEqual(rows[0]["payment"], "наличные")

    def test_topaz_race_closes_sale_with_order(self):
        st, clock, events = make("auto")
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        self.racy_cancel(nz, clock)
        st.cancel(nz)
        self.assertIsNone(nz.order)
        rows = st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payment"], "наличные")
        self.assertGreater(Decimal(rows[0]["volume"]), 0)

    def test_no_race_drops_order_without_journal(self):
        for pump in (1, 3):
            st, clock, events = make("auto")
            nz = st.find(pump, 1)
            st.preset(nz, PresetKind.MONEY, Decimal(500))
            st.poll_once()
            st.cancel(nz)
            self.assertIsNone(nz.order, f"ТРК {pump}")
            self.assertEqual(st.journal.recent(), [])
            run(st, clock, 1)
            self.assertEqual(nz.status.state, State.IDLE, f"ТРК {pump}")


class StaleTexts(unittest.TestCase):
    def test_reset_message_names_cancel_order_button(self):
        from azsfront.messages import MessageBoard, check_station
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        nz.order.reset_volume = Decimal("3.00")
        board = MessageBoard()
        check_station(board, st, datetime.now(), 0.0, 30)
        text = next(m.text for m in board.active(0.0) if m.key == "reset:3")
        self.assertIn("«Отменить заказ»", text)
        self.assertNotIn("Закрыть заказ", text)

    def test_help_text_f9_is_stop_start(self):
        from azsfront.ui.pages import HELP_TEXT
        self.assertIn("F9 — Стоп/Старт поста", HELP_TEXT)
        self.assertNotIn("блокировка поста", HELP_TEXT)

    def stop_with_race(self, pump, op):
        st, clock, events = make("auto")
        nz = st.find(pump, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        st.poll_once()
        emu, orig = nz.line.emulator, nz.line.driver.cancel

        def racy(addr):
            emu.lift(addr)
            clock.advance(2)
            return orig(addr)
        nz.line.driver.cancel = racy
        with self.assertRaises(ProtocolError) as cm:
            op(st)
        return str(cm.exception)

    def test_stop_error_on_reset_race_does_not_say_failed_to_stop(self):
        for op in (lambda st: st.stop_post(3), lambda st: st.stop_all()):
            text = self.stop_with_race(3, op)
            self.assertIn("застал налив", text)
            self.assertNotIn("не удалось остановить", text)

    def test_real_stop_failure_still_says_failed(self):
        st, clock, events = make("auto")
        nz = st.find(3, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(30))
        nz.line.emulator.lift(nz.addr)
        run(st, clock, 2)

        def boom(*a):
            raise ProtocolError("нет ответа")
        nz.line.driver.stop = boom
        with self.assertRaises(ProtocolError) as cm:
            st.stop_post(3)
        self.assertIn("не удалось остановить", str(cm.exception))


class StartAllSnapshot(unittest.TestCase):
    def test_start_all_survives_concurrent_block(self):
        """«Старт все» (поток операций) и «Стоп» поста (свой поток) одновременно: обход по снимку под замком."""
        st, clock, events = make("auto")
        st.block(1)
        st.block(2)

        class Racy(set):
            fired = False

            def __iter__(self):
                for x in super().__iter__():
                    if not Racy.fired:
                        Racy.fired = True
                        t = threading.Thread(target=st.block, args=(3,))
                        t.start()
                        t.join(0.3)          # с замком поток ждёт конца снимка, без него — меняет множество
                    yield x
        st.blocked = Racy(st.blocked)
        st.start_all()
        deadline = time.monotonic() + 5
        while 3 not in st.blocked and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertNotIn(1, st.blocked)
        self.assertNotIn(2, st.blocked)
        self.assertIn(3, st.blocked)                # заблокирован после снимка — остаётся


class Ws(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.cfg = default_config()                     # «с подтверждением»
        self.st = Station(self.cfg, Journal(":memory:"), clock=self.clock)
        self.w = Workstation(self.st, self.cfg, self.st.journal)
        self.w.resize(1280, 1024)
        self.w.show()
        app.processEvents()
        for line in self.st.lines:
            line.open()
        self.st.poll_once()
        self.addCleanup(self.st.journal.close)
        self.addCleanup(close_ws, self.w)

    def keys(self, *seq):
        for k in seq:
            if isinstance(k, str):
                for ch in k:
                    QTest.keyClick(self.w.basis_dialog or self.w.order_dialog or self.w, ch)
            else:
                QTest.keyClick(self.w.basis_dialog or self.w.order_dialog or self.w, k)
        self.w.wait_idle()

    def run_for(self, seconds, step=0.5):
        t = 0.0
        while t < seconds:
            self.clock.t += step
            self.st.poll_once()
            t += step
        self.w.refresh()

    def click(self, b):
        b.click()
        self.w.wait_idle()
        self.w.refresh()


class IskraStoppedWithoutOrderUi(Ws):
    def test_close_order_enabled_journals_and_post_reusable(self):
        p = self.w.panel
        nz = self.st.find(3, 1)
        nz.line.emulator.lift(nz.addr)                  # снятый кран выбирает топливо на посту с двумя рукавами
        self.run_for(0.5)
        self.keys("3", Qt.Key_Return, Qt.Key_Return, "1000", Qt.Key_Return)
        self.assertIsNotNone(nz.order)
        self.click(p.btn_start)
        self.run_for(3)                                 # Искра: доза на снятый кран — «Пуск» уходит сам (без перевеса крана)
        self.assertEqual(nz.status.state, State.FUELING)
        self.assertEqual(nz.status.volume, Decimal("4.5"))
        nz.order = None                                 # заказ потерян (перезапуск во время налива)
        self.click(p.btn_stop)
        self.run_for(1)
        nz.line.emulator.hang(nz.addr)
        self.run_for(1)
        self.assertEqual(nz.status.state, State.STOPPED)
        self.assertTrue(p.btn_cancel_order.isEnabled())
        self.click(p.btn_cancel_order)
        rows = self.st.journal.recent()
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["volume"]), Decimal("4.5"))
        self.run_for(1)
        self.assertEqual(p.btn_stop.text(), "Старт")
        self.click(p.btn_stop)                          # «Старт»
        self.run_for(1)
        self.assertNotIn(3, self.st.blocked)
        nz.line.emulator.lift(nz.addr)
        self.run_for(0.5)
        self.keys(Qt.Key_Return, Qt.Key_Return, "500", Qt.Key_Return)
        self.assertIsNotNone(nz.order)
        self.click(p.btn_start)
        self.run_for(0.5)
        self.assertEqual(nz.status.state, State.FUELING)        # новая доза принята, кран снят — «Пуск» ушёл сам


class OpsGrid(Ws):
    def test_three_per_row_in_two_rows(self):
        p = self.w.panel
        grid = p.ops_box.layout()
        want = [(p.btn_start, 0, 0), (p.btn_stop, 0, 1), (p.btn_cancel_order, 0, 2),
                (p.btn_resume, 1, 0), (p.btn_move, 1, 1), (p.btn_off, 1, 2)]
        for b, row, col in want:
            r, c, _, _ = grid.getItemPosition(grid.indexOf(b))
            self.assertEqual((r, c), (row, col), b.text())
        self.assertEqual((grid.rowCount(), grid.columnCount()), (2, 3))


class F9OnDisabled(Ws):
    def test_f9_on_disabled_post_does_nothing(self):
        self.w.select(1)
        self.st.disable(1)
        self.w.refresh()
        self.assertFalse(self.w.panel.btn_stop.isEnabled())
        QTest.keyClick(self.w, Qt.Key_F9)
        self.w.wait_idle()
        self.assertNotIn(1, self.st.blocked)
        self.assertIn(1, self.st.disabled)


class TankStripInPlace(unittest.TestCase):
    def views(self, remaining, low=False, n=3):
        from azsfront.tanks import TankView
        return [TankView(i + 1, "АИ-92", Decimal(remaining), Decimal(0), 0.5, low) for i in range(n)]

    def test_same_chips_after_refresh(self):
        from azsfront.ui.tankstrip import TankStrip
        strip = TankStrip()
        self.addCleanup(strip.deleteLater)
        strip.set_views(self.views(5000))
        chips = list(strip.chips)
        clicks = []
        strip.chosen.connect(lambda: clicks.append(1))
        style = chips[0].styleSheet()
        strip.set_views(self.views(4000, low=True))
        self.assertEqual([id(c) for c in strip.chips], [id(c) for c in chips])
        self.assertTrue(all(a is b for a, b in zip(strip.chips, chips)))
        self.assertIn("4 000 л", chips[0].text())
        self.assertNotEqual(chips[0].styleSheet(), style)          # стал жёлтым
        chips[1].click()
        self.assertEqual(clicks, [1])                               # щелчок не потерян, сигнал один
        strip.set_views(self.views(4000, n=2))                      # число резервуаров изменилось — перестроение
        self.assertEqual(len(strip.chips), 2)
        strip.set_error()
        self.assertEqual(strip.chips, [])
        strip.set_views(self.views(3000, n=2))
        self.assertEqual(len(strip.chips), 2)
        self.assertFalse(strip.error_label.isVisible())


class PublicWholeLiters(unittest.TestCase):
    def test_fmt_whole_liters_public(self):
        import azsfront.messages as messages
        from azsfront.tanks import fmt_whole_liters
        self.assertEqual(fmt_whole_liters(Decimal("6484.5")), "6 485")
        self.assertFalse(hasattr(messages, "_whole"))


class RowFonts(Ws):
    def test_row_labels_use_base_font_like_captions(self):
        from azsfront.ui.theme import FONT, MONO
        # макет: один шрифт; топливо 14 px жирно, заметка 12 px, цифры — тем же шрифтом (табличные цифры)
        for pump, row in self.w.posts.rows.items():
            self.assertEqual((row.fuel.font().family(), row.fuel.font().pixelSize()), (FONT, 14), f"ТРК {pump}")
            for lb in (row.order, row.problem):
                self.assertEqual((lb.font().family(), lb.font().pixelSize()), (FONT, 12), f"ТРК {pump}")
            self.assertEqual(row.num.font().family(), FONT)
            self.assertTrue(row.num.font().bold())
            for lb in (row.liters, row.amount):
                self.assertEqual(lb.font().family(), FONT)
                self.assertNotEqual(lb.font().family(), MONO)


if __name__ == "__main__":
    unittest.main()
