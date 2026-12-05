"""Правки финального ревью рабочего места: Отмена/Закрыть/Долив, Ctrl+F9 везде, «Стоп все» вне очереди, выход."""

import os
import sys
import tempfile
import threading
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import ProtocolError, State  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def config3() -> dict:
    cfg = default_config()                  # раздел "workstation" пуст -> режим «с подтверждением»
    cfg["lines"] = [{
        "name": "Линия 1", "protocol": "topaz20", "port": "emulator", "baudrate": 4800, "bytesize": 7,
        "parity": "E", "stopbits": 2, "currency_decimals": 2, "emulator_flow": "1.5",
        "nozzles": [{"addr": p, "pump": p, "number": 1, "fuel": "АИ-92", "price": "61.50"} for p in (1, 2, 3)],
    }]
    return cfg


def keys(w, *seq):
    for k in seq:
        target = w.basis_dialog or w.order_dialog or w
        if isinstance(k, str):
            for ch in k:
                QTest.keyClick(w.basis_dialog or w.order_dialog or w, ch)
        else:
            QTest.keyClick(target, k)
    w.wait_idle()


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.cfg = config3()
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

    def run_for(self, seconds, step=0.5):
        t = 0.0
        while t < seconds:
            self.clock.t += step
            self.st.poll_once()
            t += step
        self.w.refresh()

    def order(self, pump=1, rub="500"):
        keys(self.w, str(pump), Qt.Key_Return, Qt.Key_Return, rub, Qt.Key_Return)
        self.w.refresh()
        return self.st.find(pump, 1)

    def start(self, nz):
        self.w.panel.btn_start.click()
        self.w.wait_idle()
        self.st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)


class PanelOperations(Base):
    def test_cash_order_stop_then_close_frees_post_and_journals_payment(self):
        p = self.w.panel
        nz = self.order()
        self.assertTrue(p.btn_cancel_order.isEnabled())          # удержанный заказ можно закрыть
        self.start(nz)
        nz.line.emulator.lift(nz.addr)
        self.run_for(2)
        self.assertEqual(nz.status.state, State.FUELING)
        self.assertTrue(p.btn_cancel_order.isEnabled())           # и во время налива (с вопросом об останове)
        p.btn_stop.click()
        self.w.wait_idle()
        self.run_for(1)
        self.assertTrue(nz.awaiting)
        self.assertIsNotNone(nz.order)
        self.assertTrue(p.btn_cancel_order.isEnabled())
        self.assertFalse(p.btn_resume.isEnabled())               # пост заблокирован «Стопом» — без долива
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertIsNone(nz.order)
        self.assertFalse(nz.awaiting)
        row = self.st.journal.recent()[0]
        self.assertEqual(row["payment"], "наличные")
        self.assertEqual(Decimal(row["prepaid"]), Decimal(500))
        self.assertGreater(Decimal(row["volume"]), 0)
        nz.line.emulator.hang(nz.addr)
        p.btn_stop.click()                                   # «Старт»: снять блокировку «Стопа»
        self.w.wait_idle()
        self.run_for(1)
        self.assertTrue(p.btn_order.isEnabled())             # пост свободен — новый заказ
        keys(self.w, Qt.Key_Return, Qt.Key_Return, "300", Qt.Key_Return)
        self.assertEqual(nz.order.value, 300)

    def test_held_order_cancel_frees_post_and_sends_nothing(self):
        p = self.w.panel
        nz = self.order()
        sent = []
        drv = nz.line.driver
        for name in ("preset", "cancel", "stop"):
            orig = getattr(drv, name)
            setattr(drv, name, lambda *a, n=name, o=orig: (sent.append(n), o(*a))[1])
        self.assertTrue(p.btn_cancel_order.isEnabled())
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.w.refresh()
        self.assertIsNone(nz.order)
        self.assertEqual(sent, [])
        self.assertTrue(p.btn_order.isEnabled())

    def test_stop_blocks_post_and_second_press_is_start(self):
        p = self.w.panel
        self.assertEqual(p.btn_stop.text(), "Стоп")
        p.btn_stop.click()
        self.w.wait_idle()
        self.w.refresh()
        self.assertIn(1, self.st.blocked)
        self.assertEqual(p.btn_stop.text(), "Старт")
        p.btn_stop.click()
        self.w.wait_idle()
        self.w.refresh()
        self.assertNotIn(1, self.st.blocked)
        self.assertEqual(p.btn_stop.text(), "Стоп")
        self.assertFalse(hasattr(p, "btn_block"))

    def test_failed_stop_keeps_stop_button_and_retries(self):
        p = self.w.panel
        nz = self.order()
        self.start(nz)
        nz.line.emulator.lift(nz.addr)
        self.run_for(2)
        self.assertEqual(nz.status.state, State.FUELING)
        calls = []
        real = nz.line.driver.stop

        def boom(*a):
            calls.append(1)
            raise ProtocolError("нет ответа")
        nz.line.driver.stop = boom
        p.btn_stop.click()
        self.w.wait_idle()
        self.w.refresh()
        self.assertIn(1, self.st.blocked)
        self.assertEqual(nz.status.state, State.FUELING)
        self.assertEqual(p.btn_stop.text(), "Стоп")          # льёт — не «Старт»
        p.btn_stop.click()
        self.w.wait_idle()
        self.assertEqual(len(calls), 2)                      # повторный останов
        self.assertIn(1, self.st.blocked)                    # блок не снят
        nz.line.driver.stop = real
        p.btn_stop.click()
        self.w.wait_idle()
        self.run_for(1)
        self.assertNotEqual(nz.status.state, State.FUELING)
        self.w.refresh()
        self.assertEqual(p.btn_stop.text(), "Старт")

    def test_post_stop_runs_while_slow_op_occupies_worker(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.w.run(lambda: release.wait(10))
        self.w.panel.btn_stop.click()
        done = threading.Event()
        self.w._post_stop_pool.submit(done.set)
        self.assertTrue(done.wait(5))
        self.assertIn(1, self.st.blocked)
        self.assertFalse(release.is_set())
        release.set()
        self.w.wait_idle()

    def test_f9_does_the_same_as_stop_button(self):
        QTest.keyClick(self.w, Qt.Key_F9)
        self.w.wait_idle()
        self.assertIn(1, self.st.blocked)
        QTest.keyClick(self.w, Qt.Key_F9)
        self.w.wait_idle()
        self.assertNotIn(1, self.st.blocked)

    def test_stop_on_authorized_holds_order_and_close_order_sends_no_cancel(self):
        p = self.w.panel
        nz = self.order()
        self.start(nz)
        p.btn_stop.click()
        self.w.wait_idle()
        self.assertIn(1, self.st.blocked)
        self.assertTrue(nz.order.held)
        sent = []
        drv = nz.line.driver
        for name in ("preset", "cancel", "stop"):
            orig = getattr(drv, name)
            setattr(drv, name, lambda *a, n=name, o=orig: (sent.append(n), o(*a))[1])
        self.w.refresh()
        p.btn_cancel_order.click()
        self.w.wait_idle()
        self.assertIsNone(nz.order)
        self.assertEqual(sent, [])

    def test_stop_with_poured_fuel_then_close_order_journals_with_basis(self):
        p = self.w.panel
        nz = self.order()
        self.start(nz)
        nz.line.emulator.lift(nz.addr)
        self.run_for(2)
        self.assertEqual(nz.status.state, State.FUELING)
        self.assertTrue(p.btn_cancel_order.isEnabled())           # во время налива доступна (с вопросом)
        p.btn_stop.click()
        self.w.wait_idle()
        self.run_for(1)
        self.assertIn(1, self.st.blocked)
        self.assertNotEqual(nz.status.state, State.FUELING)
        self.assertTrue(p.btn_cancel_order.isEnabled())
        p.btn_cancel_order.click()
        self.w.wait_idle()
        row = self.st.journal.recent()[0]
        self.assertEqual(row["payment"], "наличные")
        self.assertGreater(Decimal(row["volume"]), 0)
        self.assertIsNone(nz.order)

    def test_underfill_resume_continues(self):
        p = self.w.panel
        nz = self.order()
        self.start(nz)
        emu = nz.line.emulator
        emu.lift(nz.addr)
        self.run_for(2)
        emu.hang(nz.addr)                                    # повесили раньше дозы -> недолив
        self.run_for(1)
        self.assertTrue(nz.awaiting)
        part = nz.status.volume
        self.assertTrue(p.btn_resume.isEnabled())
        p.btn_resume.click()
        self.w.wait_idle()
        self.assertFalse(nz.awaiting)
        self.st.poll_once()
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        emu.lift(nz.addr)
        self.run_for(2)
        self.assertEqual(nz.status.state, State.FUELING)
        self.assertGreater(nz.status.volume, part)

    def test_buttons_disabled_without_order(self):
        p = self.w.panel
        self.w.select(2)
        for b in (p.btn_cancel_order, p.btn_resume):
            self.assertFalse(b.isEnabled())
            self.assertTrue(b.isVisible())

    def test_start_all_label(self):
        self.assertEqual(self.w.panel.btn_start_all.text(), "Старт все")


class CtrlF9Everywhere(Base):
    def test_ctrl_f9_with_overlay_open(self):
        self.w.panel.items["Продажи"].click()
        self.assertTrue(self.w.overlay.isVisible())
        QTest.keyClick(self.w.overlay, Qt.Key_F9, Qt.ControlModifier)
        self.w.wait_idle()
        self.assertEqual(self.st.blocked, set(self.st.pumps()))

    def test_ctrl_f9_with_order_dialog_open(self):
        keys(self.w, "2", Qt.Key_Return, Qt.Key_Return, "5")
        d = self.w.order_dialog
        self.assertIsNotNone(d)
        QTest.keyClick(d, Qt.Key_F9, Qt.ControlModifier)
        self.w.wait_idle()
        self.assertEqual(self.st.blocked, set(self.st.pumps()))

    def test_ctrl_f9_on_main_screen_once(self):
        calls = []
        self.st.stop_all = lambda: calls.append(1)
        QTest.keyClick(self.w, Qt.Key_F9, Qt.ControlModifier)
        self.w.wait_idle()
        self.assertEqual(calls, [1])


class StopAllOutOfQueue(Base):
    def _slow_post_stop(self):
        gate, calls = threading.Event(), []
        self.addCleanup(gate.set)

        def slow_stop_post(pump):
            calls.append(pump)
            gate.wait(5)
        self.st.stop_post = slow_stop_post
        return gate, calls

    def test_repeated_post_stop_runs_once(self):
        gate, calls = self._slow_post_stop()
        for _ in range(3):
            self.w.panel.btn_stop.click()
        gate.set()
        self.w.wait_idle()
        self.assertEqual(calls, [1])
        self.w.panel.btn_stop.click()                        # после завершения — снова можно
        self.w.wait_idle()
        self.assertEqual(calls, [1, 1])

    def test_stop_all_does_not_wait_for_slow_post_stop(self):
        gate, calls = self._slow_post_stop()
        self.w.panel.btn_stop.click()
        QTest.keyClick(self.w, Qt.Key_F9, Qt.ControlModifier)
        done = threading.Event()
        self.w._stop_pool.submit(done.set)
        self.assertTrue(done.wait(5))
        self.assertEqual(self.st.blocked, set(self.st.pumps()))
        self.assertFalse(gate.is_set())                      # «Стоп» поста всё ещё в работе
        gate.set()
        self.w.wait_idle()

    def test_stop_all_completes_while_slow_op_occupies_worker(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.w.run(lambda: release.wait(10))                 # «зависшая» операция в очереди
        self.w.panel.btn_stop_all.click()
        done = threading.Event()
        self.w._stop_pool.submit(done.set)
        self.assertTrue(done.wait(5))
        self.assertEqual(self.st.blocked, set(self.st.pumps()))
        self.assertFalse(release.is_set())                   # рабочий поток всё ещё занят
        release.set()
        self.w.wait_idle()

    def test_double_press_runs_once(self):
        gate, calls = threading.Event(), []
        self.addCleanup(gate.set)

        def slow_stop_all():
            calls.append(1)
            gate.wait(5)
        self.st.stop_all = slow_stop_all
        self.w.panel.btn_stop_all.click()
        self.w.panel.btn_stop_all.click()
        QTest.keyClick(self.w, Qt.Key_F9, Qt.ControlModifier)
        gate.set()
        self.w.wait_idle()
        self.assertEqual(calls, [1])
        self.w.panel.btn_stop_all.click()                    # после завершения — снова можно
        self.w.wait_idle()
        self.assertEqual(calls, [1, 1])


class ExitWithOrders(Base):
    """Выход из «Управления» запрещён, пока есть активные операции: красное «Выход невозможен: …», окно остаётся."""

    def exit_text(self, w=None):
        w = w or self.w
        return next((m.text for m in w.board.active(w.clock()) if m.key == "exit"), "")

    def test_workstation_exit_without_orders(self):
        got = []
        self.w.exit_requested.connect(lambda: got.append(1))
        self.w.btn_exit.click()
        self.assertEqual(got, [1])
        self.assertEqual(self.exit_text(), "")

    def test_workstation_exit_with_orders_refused(self):
        got = []
        self.w.exit_requested.connect(lambda: got.append(1))
        self.order(3)
        self.order(1)
        self.w.btn_exit.click()
        self.assertEqual(got, [])                            # окно остаётся
        self.assertEqual(self.exit_text(), "Выход невозможен: ТРК 1 — заказ; ТРК 3 — заказ")
        for pump in (1, 3):                                  # заказы сняты — выход как обычно
            self.st.cancel(self.st.find(pump, 1))
        self.w.btn_exit.click()
        self.assertEqual(got, [1])

    def test_main_menu_close_with_orders_refused(self):
        cfg = config3()
        st = Station(cfg, Journal(":memory:"))
        self.addCleanup(st.journal.close)
        m = MainMenu(st, cfg, st.journal, Path(tempfile.gettempdir()) / "nope-config.json")
        self.addCleanup(m.gauges.stop)
        m.show()
        for line in st.lines:
            line.open()
        st.poll_once()
        nz = st.find(2, 1)
        m.shift.sj.open("Иванов И. И.", "", "2026-10-25T08:00:00")      # при закрытой смене станция заказ не берёт
        st.preset(nz, *_money(700))
        try:
            m.buttons["Выход"].click()
            self.assertTrue(m.isVisible())
            self.assertFalse(st._stop.is_set())
            self.assertIsNotNone(m.workstation)              # оператору показаны посты и причина
            self.assertEqual(self.exit_text(m.workstation), "Выход невозможен: ТРК 2 — заказ")
            m.close()                                        # крестик / Alt+F4 — так же
            self.assertTrue(m.isVisible())
            self.assertFalse(st._stop.is_set())
        finally:
            st.cancel(nz)
            m.close()
        self.assertFalse(m.isVisible())
        self.assertTrue(st._stop.is_set())


class BloknotFixes(Base):
    def red(self):
        return {m.key: m.text for m in self.w.board.active(self.w.clock())}

    def test_failed_read_does_not_overwrite_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bloknot.txt"
            original = "Передать смену: колонка 3 шумит".encode("cp1251")
            path.write_bytes(original)
            self.w.settings["bloknot"] = str(path)
            self.w.panel.items["Блокнот оператора"].click()
            self.assertIn("bloknot", self.red())
            self.w.overlay.body.edit.setPlainText("новый текст")
            self.w.overlay.close_overlay()
            self.assertEqual(path.read_bytes(), original)

    def test_red_message_cleared_after_successful_save(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "f.txt"
            blocker.write_text("x")
            self.w.settings["bloknot"] = str(blocker / "bloknot.txt")
            self.w.panel.items["Блокнот оператора"].click()
            self.w.overlay.body.edit.setPlainText("текст")
            self.w.overlay.close_overlay()
            self.assertIn("Не удалось сохранить блокнот", self.red().get("bloknot", ""))
            good = Path(d) / "ok.txt"
            self.w.settings["bloknot"] = str(good)
            self.w.panel.items["Блокнот оператора"].click()
            self.w.overlay.body.edit.setPlainText("текст")
            self.w.overlay.close_overlay()
            self.assertEqual(good.read_text(encoding="utf-8"), "текст")
            self.assertNotIn("bloknot", self.red())


def _money(v):
    from azsfront.protocols.common import PresetKind
    return PresetKind.MONEY, Decimal(v)


if __name__ == "__main__":
    unittest.main()
