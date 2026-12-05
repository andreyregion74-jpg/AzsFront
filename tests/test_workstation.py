"""Главный экран оператора: каркас, посты, корзина, панель поста, строка сообщений (offscreen)."""

import os
import sys
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtWidgets import QLabel  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind, ProtocolError  # noqa: E402
from azsfront.ui.postmodel import PostColor  # noqa: E402
from azsfront.ui.theme import MONO  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()

_journals: list = []                    # закрываются после модуля — без ResourceWarning в выводе


def _journal(path: str = ":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()



def config_with(pumps: int) -> dict:
    cfg = default_config()
    cfg["lines"] = [{
        "name": "Линия 1", "protocol": "topaz20", "port": "emulator", "baudrate": 4800, "bytesize": 7,
        "parity": "E", "stopbits": 2, "currency_decimals": 2, "emulator_flow": "1.5",
        "nozzles": [{"addr": p, "pump": p, "number": 1, "fuel": "АИ-92", "price": "61.50"}
                    for p in range(1, pumps + 1)],
    }]
    return cfg


def make(pumps: int | None = None, size=(1280, 1024)):
    cfg = default_config() if pumps is None else config_with(pumps)
    st = Station(cfg, _journal())
    w = Workstation(st, cfg, st.journal)
    w.resize(*size)
    w.show()
    app.processEvents()
    return st, w


class WorkstationTests(unittest.TestCase):
    def test_ten_posts_fit_1280x1024(self):
        st, w = make(10)
        self.assertGreaterEqual(w.basket.height(), w.basket.minimumHeight())
        self.assertLessEqual(w.posts.row_height() * 11, w.posts.height())     # строки не меньше минимума
        self.assertFalse(w.posts.scroll_visible())
        close_ws(w)

    def test_basket_keeps_two_rows_with_16_posts(self):
        st, w = make(16)
        ten = make(10)[1]
        self.assertFalse(w.posts.scroll_visible())      # макет: прокрутки нет, строки сжимаются
        self.assertEqual(w.basket.minimumHeight(), ten.basket.minimumHeight())
        self.assertGreaterEqual(w.basket.height(), w.basket.minimumHeight())
        close_ws(w)
        close_ws(ten)

    def test_row_updates_from_poll_thread(self):
        st, w = make()
        errors = []
        old = threading.excepthook
        threading.excepthook = lambda a: errors.append(a)
        try:
            nz = st.find(1, 1)
            nz.line.emulator.lift(nz.addr)
            t = threading.Thread(target=st.poll_once)
            t.start()
            t.join()
            app.processEvents()
            w.tick()                    # обновление коалесцируется до ближайшего tick()
        finally:
            threading.excepthook = old
        self.assertEqual(errors, [])
        self.assertEqual(w.posts.view_of(1).color, PostColor.NOZZLE_UP)
        close_ws(w)

    def test_wrong_fuel_lifted_red_row_no_message_no_start(self):
        st, w = make()
        nz, other = st.find(1, 1), st.find(1, 2)            # заказ на АИ-92, снят АИ-95
        st.start_mode = "confirm"                           # заказ ждёт «Пуск»
        for line in st.lines:
            line.open()
        st.poll_once()
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        w.select(1)
        other.line.emulator.lift(other.addr)
        st.poll_once()
        w.refresh()
        self.assertEqual(w.posts.view_of(1).color, PostColor.WRONG_FUEL)
        self.assertEqual(w.board.keys(), [])                # только красная строка поста, внизу ничего
        self.assertFalse(w.panel.btn_start.isEnabled())
        other.line.emulator.hang(other.addr)
        st.poll_once()
        w.refresh()
        self.assertTrue(w.panel.btn_start.isEnabled())
        st.cancel(nz)
        close_ws(w)

    def test_red_message_shown_and_post_highlighted(self):
        st, w = make()
        nz = st.find(2, 1)

        real = nz.line.driver.poll
        dead_addrs = {n.addr for n in st.nozzles if n.pump == 2 and n.line is nz.line}

        def dead(addr):
            if addr in dead_addrs:
                raise ProtocolError("нет ответа")
            return real(addr)
        nz.line.driver.poll = dead
        st.poll_once()
        app.processEvents()
        w.tick()
        self.assertIn("Нет связи с ТРК 2", w.status.text.text())
        self.assertEqual(w.posts.highlighted, 2)
        close_ws(w)

    def test_unavailable_buttons_disabled_not_hidden(self):
        st, w = make()
        w.select(1)
        self.assertFalse(w.panel.btn_cancel_order.isEnabled())
        self.assertTrue(w.panel.btn_cancel_order.isVisible())
        self.assertFalse(w.panel.btn_move.isEnabled())
        close_ws(w)

    def test_start_without_link_posts_red_message(self):
        from decimal import Decimal
        from azsfront.protocols.common import PresetKind, State
        st, w = make()
        nz = st.find(1, 1)
        st.poll_once()
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertTrue(nz.order.held)
        nz.status = type(nz.status)(State.OFFLINE)
        w.select(1)
        w.panel.update_for(1, w.posts.view_of(1))
        w.panel.btn_start.click()
        w.wait_idle()
        self.assertTrue(any(m.key == "op:1" for m in w.board.active(w.clock())))
        self.assertIsNotNone(nz.order)          # заказ не потерян
        close_ws(w)


    def test_digits_are_monospace_under_stylesheet(self):
        st, w = make()
        row = w.posts.rows[1]
        from PySide6.QtGui import QFont
        from azsfront.ui.theme import FONT
        for lb in (row.liters, row.amount):
            f = lb.font()                   # после polish: QSS не должен затирать заданный шрифт
            self.assertEqual(f.family(), FONT)          # макет: один шрифт, цифры табличные (tnum)
            self.assertNotEqual(f.family(), MONO)
            self.assertEqual(f.featureValue(QFont.Tag("tnum")), 1)
        self.assertEqual(w.panel.header.font().pixelSize(), 16)        # заголовок панели — 16 px (макет v7)
        close_ws(w)

    def test_operation_errors_incl_oserror_become_red_message(self):
        st, w = make()

        def boom():
            raise OSError("порт закрыт")
        from unittest import mock
        with mock.patch("azsfront.ui.workstation.traceback.print_exc"):     # чтобы вывод тестов был чистым
            w.run(boom, pump=2)
            w.wait_idle()
        msgs = {m.key: m.text for m in w.board.active(w.clock())}
        self.assertEqual(msgs.get("op:2"), "порт закрыт")
        w.run(lambda: None, pump=2)
        w.wait_idle()
        self.assertNotIn("op:2", {m.key for m in w.board.active(w.clock())})
        close_ws(w)

    def test_operations_run_off_gui_thread_in_order(self):
        st, w = make()
        seen = []
        w.run(lambda: seen.append((1, threading.current_thread() is threading.main_thread())))
        w.run(lambda: seen.append((2, threading.current_thread() is threading.main_thread())))
        w.wait_idle()
        self.assertEqual(seen, [(1, False), (2, False)])
        close_ws(w)

    def test_io_events_ignored_and_refresh_coalesced(self):
        st, w = make()
        calls = []
        real = w.posts.set_views
        w.posts.set_views = lambda v: (calls.append(1), real(v))
        for _ in range(5):
            w.events.emit("io", ("l", "tx", b""))
        for _ in range(5):
            w.events.emit("status", None)
        app.processEvents()
        self.assertEqual(calls, [])             # сами события не перерисовывают
        w.tick()
        w.tick()
        self.assertEqual(len(calls), 1)         # одно обновление на все события
        close_ws(w)

    def test_row_not_restyled_when_unchanged(self):
        st, w = make()
        st.poll_once()
        w.tick()
        row = w.posts.rows[1]
        hits = []
        real = row.setStyleSheet
        row.setStyleSheet = lambda x: (hits.append(1), real(x))
        w._dirty = True
        w.tick()
        w.posts.highlight(None)
        self.assertEqual(hits, [])
        close_ws(w)


class SidebarTests(unittest.TestCase):
    def test_cash_dependent_items_disabled_with_reason(self):
        st, w = make()
        a = w.panel.items["Возмещение ущерба"]
        self.assertFalse(a.isEnabled())
        self.assertIn("Касса", a.toolTip())
        self.assertIn("пароль менеджера", w.panel.items["Произвольный чек"].toolTip())
        self.assertFalse(w.panel.items["Магазин"].isEnabled())
        self.assertIn("Магазин", w.panel.items["Магазин"].toolTip())
        self.assertTrue(w.panel.items["Блокнот оператора"].isEnabled())
        close_ws(w)

    def test_overlay_keeps_posts_strip(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        st, w = make(3)
        w.panel.items["Продажи"].click()
        app.processEvents()
        self.assertTrue(w.overlay.isVisible())
        self.assertTrue(w.overlay.strip.isVisible())
        self.assertEqual(sorted(w.overlay.strip.rows), [1, 2, 3])
        self.assertTrue(w.overlay.strip.height() < 80)
        w.overlay.open("Другое", QLabel("x"))           # второй оверлей не открывается, содержимое заменяется
        self.assertEqual(len(w.findChildren(type(w.overlay))), 1)
        QTest.keyClick(w.overlay, Qt.Key_Escape)
        self.assertFalse(w.overlay.isVisible())
        close_ws(w)

    def test_bloknot_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            st, w = make()
            path = Path(d) / "bloknot.txt"
            w.settings["bloknot"] = str(path)
            w.panel.items["Блокнот оператора"].click()
            w.overlay.body.edit.setPlainText("Передать смену: колонка 3 шумит")
            w.overlay.close_overlay()
            self.assertEqual(path.read_text(encoding="utf-8"), "Передать смену: колонка 3 шумит")
            w.panel.items["Блокнот оператора"].click()
            self.assertEqual(w.overlay.body.edit.toPlainText(), "Передать смену: колонка 3 шумит")
            w.overlay.close_overlay()
            close_ws(w)

    def test_calculator_uses_injected_launcher(self):
        st, w = make()
        calls = []
        w.launcher = lambda *a: calls.append(a)
        w.panel.items["Калькулятор"].click()
        self.assertEqual(calls, [("calc.exe",)])
        close_ws(w)

    def test_tech_act_pdf_written(self):
        import tempfile
        from decimal import Decimal
        from azsfront.protocols.common import PresetKind
        cfg = config_with(2)
        cfg["workstation"] = {"start_mode": "auto"}
        with tempfile.TemporaryDirectory() as d:
            st = Station(cfg, _journal())
            w = Workstation(st, cfg, st.journal)
            w.resize(1280, 1024)
            w.show()
            w.pdf_dir = d
            nz = st.find(1, 1)
            st.poll_once()
            st.preset(nz, PresetKind.VOLUME, Decimal(5), payment="технологический отпуск")
            nz.line.emulator.lift(nz.addr)
            for i in range(80):
                st.poll_once()
                if i == 45:
                    nz.line.emulator.hang(nz.addr)          # налив 5 л закончен — повесить пистолет
                if st.journal.recent(1):
                    break
                time.sleep(0.1)
            self.assertTrue(st.journal.recent(1))
            w.panel.items["Акт технологического отпуска"].click()
            page = w.overlay.body
            self.assertIn("5,00", page.preview.toPlainText())
            page.btn_pdf.click()
            files = list(Path(d).glob("akt_teh_*.pdf"))
            self.assertEqual(len(files), 1)
            self.assertRegex(files[0].name, r"^akt_teh_\d{8}_\d{6}\.pdf$")
            self.assertGreater(files[0].stat().st_size, 0)
            page.btn_excel.click()
            xl = list(Path(d).glob("akt_teh_*.xlsx"))
            self.assertEqual(len(xl), 1)
            self.assertGreater(xl[0].stat().st_size, 0)
            self.assertTrue(page.info.text().startswith("Сохранено: "))
            w.overlay.close_overlay()
            close_ws(w)

    def test_bloknot_unwritable_path_closes_overlay_with_red_message(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "f.txt"
            blocker.write_text("x")
            st, w = make()
            w.settings["bloknot"] = str(blocker / "bloknot.txt")      # родитель — файл: запись невозможна
            w.panel.items["Блокнот оператора"].click()
            w.overlay.body.edit.setPlainText("текст")
            w.overlay.close_overlay()
            self.assertFalse(w.overlay.isVisible())
            msgs = {m.key: m.text for m in w.board.active(w.clock())}
            self.assertIn("Не удалось сохранить блокнот", msgs.get("bloknot", ""))
            close_ws(w)

    def test_bloknot_non_utf8_file_still_opens(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "b.txt"
            path.write_bytes(bytes([0xFF, 0xFE, 0x80, 0x81]))
            st, w = make()
            w.settings["bloknot"] = str(path)
            w.panel.items["Блокнот оператора"].click()
            self.assertTrue(w.overlay.isVisible())
            self.assertIn("bloknot", {m.key for m in w.board.active(w.clock())})
            w.overlay.close_overlay()
            close_ws(w)

    def test_overlay_swallows_keys_except_escape(self):
        from decimal import Decimal
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from azsfront.protocols.common import PresetKind
        st, w = make()
        nz = st.find(1, 1)
        st.poll_once()
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        self.assertTrue(nz.order.held)
        w.panel.items["Продажи"].click()
        ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier, " ")
        ev.ignore()
        app.sendEvent(w.overlay, ev)
        w.wait_idle()
        self.assertTrue(ev.isAccepted())            # не ушло наверх, на рабочее место
        self.assertTrue(nz.order.held)
        self.assertTrue(w.overlay.isVisible())
        close_ws(w)

    def test_click_on_strip_post_closes_overlay_and_selects(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        st, w = make(3)
        w.panel.items["Продажи"].click()
        QTest.mouseClick(w.overlay.strip.rows[2], Qt.LeftButton)
        self.assertFalse(w.overlay.isVisible())
        self.assertEqual(w.selected, 2)
        close_ws(w)

    def test_exit_emits_signal_and_workstation_stays_open(self):
        st, w = make()
        got = []
        w.exit_requested.connect(lambda: got.append(1))
        w.btn_exit.click()
        self.assertEqual(got, [1])
        self.assertTrue(w.isVisible())
        close_ws(w)

    def test_help_lists_hotkeys(self):
        st, w = make()
        w.panel.items["Справка по клавишам"].click()
        text = w.overlay.body.text()
        for s in ("Ctrl+F9", "F2", "F11", "F12", "основание"):
            self.assertIn(s, text)
        w.overlay.close_overlay()
        close_ws(w)

    def test_back_button_closes_overlay(self):
        st, w = make()
        w.panel.items["Продажи"].click()
        w.overlay.back.click()
        self.assertFalse(w.overlay.isVisible())
        close_ws(w)

    def test_strip_refreshes_while_overlay_open(self):
        st, w = make(2)
        w.panel.items["Продажи"].click()
        nz = st.find(1, 1)
        nz.line.emulator.lift(nz.addr)
        st.poll_once()
        app.processEvents()
        w.tick()
        self.assertEqual(w.overlay.strip.view_of(1).color, PostColor.NOZZLE_UP)
        close_ws(w)


def keys(w, *seq):
    """Нажатия по порядку: строка — набор текста, Qt.Key — одна клавиша; цель — окно заказа, если открыто."""
    from PySide6.QtTest import QTest
    for k in seq:
        target = w.basis_dialog or w.order_dialog or w
        if isinstance(k, str):
            for ch in k:
                QTest.keyClick(target, ch)
                target = w.basis_dialog or w.order_dialog or w
        else:
            QTest.keyClick(target, k)
    w.wait_idle()


class HotkeyTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtCore import Qt
        self.Qt = Qt
        self.st, self.w = make(3)
        self.st.poll_once()                 # без start(): состояния постов берём вручную

    def tearDown(self):
        close_ws(self.w)

    def order3(self):
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return, Qt.Key_Return, "1000", Qt.Key_Return)
        return self.st.find(3, 1)

    def test_three_enter_1000_enter_creates_held_order(self):
        nz = self.order3()
        self.assertEqual(nz.order.value, 1000)
        self.assertTrue(nz.order.held)
        self.assertEqual(nz.order.payment, "наличные")
        self.assertEqual(nz.status.state.name, "IDLE")
        self.assertIsNone(self.w.order_dialog)

    def test_slash_opens_in_liters(self):
        from azsfront.protocols.common import PresetKind
        Qt = self.Qt
        keys(self.w, "3", "/", Qt.Key_Return, "40", Qt.Key_Return)
        o = self.st.find(3, 1).order
        self.assertEqual(o.kind, PresetKind.VOLUME)
        self.assertEqual(o.value, 40)

    def test_f2_inside_dialog_toggles(self):
        from azsfront.ui.orderlogic import Unit
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return, Qt.Key_Return, "40", Qt.Key_F2)
        d = self.w.order_dialog
        self.assertEqual(d.draft.unit, Unit.LITERS)
        self.assertTrue(d.sum_label.text().startswith("40 л = "), d.sum_label.text())

    def test_space_allows_held_order(self):
        Qt = self.Qt
        nz = self.order3()
        keys(self.w, Qt.Key_Space)
        self.st.poll_once()
        self.assertEqual(nz.status.state.name, "AUTHORIZED")
        self.assertFalse(nz.order.held)

    def test_space_with_overlay_open_does_not_start(self):
        from PySide6.QtTest import QTest
        Qt = self.Qt
        nz = self.order3()
        self.w.panel.items["Продажи"].click()
        QTest.keyClick(self.w.overlay, Qt.Key_Space)
        QTest.keyClick(self.w, Qt.Key_Space)
        self.w.wait_idle()
        self.st.poll_once()
        self.assertTrue(nz.order.held)
        self.assertEqual(nz.status.state.name, "IDLE")

    def test_f12_does_nothing(self):
        Qt = self.Qt
        mode = self.st.start_mode
        keys(self.w, Qt.Key_F12)
        from PySide6.QtTest import QTest
        QTest.keyClick(self.w, Qt.Key_F12, Qt.ControlModifier)
        self.assertEqual(self.st.start_mode, mode)

    def test_ctrl_f9_blocks_all(self):
        from PySide6.QtTest import QTest
        QTest.keyClick(self.w, self.Qt.Key_F9, self.Qt.ControlModifier)
        self.w.wait_idle()
        self.assertEqual({p for p in self.st.pumps()}, set(self.st.blocked))
        self.w.tick()
        self.assertTrue(all(self.w.posts.view_of(p).color == PostColor.BLOCKED for p in self.st.pumps()))

    def test_f9_toggles_selected_block(self):
        Qt = self.Qt
        keys(self.w, "2", Qt.Key_F9)
        self.assertEqual(self.st.blocked, {2})
        keys(self.w, Qt.Key_F9)
        self.assertEqual(self.st.blocked, set())

    def test_arrows_home_end_and_zero(self):
        Qt = self.Qt
        keys(self.w, Qt.Key_End)
        self.assertEqual(self.w.selected, 3)
        keys(self.w, Qt.Key_Up)
        self.assertEqual(self.w.selected, 2)
        keys(self.w, Qt.Key_Home)
        self.assertEqual(self.w.selected, 1)
        keys(self.w, "0")
        self.assertEqual(self.w.selected, 0)
        keys(self.w, Qt.Key_Return)
        self.assertIsNone(self.w.order_dialog)

    def test_double_enter_second_order_rejected(self):
        Qt = self.Qt
        nz = self.order3()
        keys(self.w, Qt.Key_Return, "500", Qt.Key_Return)
        self.assertEqual(nz.order.value, 1000)
        self.assertTrue(any("уже есть" in m.text for m in self.w.board.history()))

    def test_liters_over_threshold_asks_and_no_cancels(self):
        from azsfront.ui.orderdialog import OrderDialog
        Qt = self.Qt
        asked = []
        old = OrderDialog.ask_confirm
        OrderDialog.ask_confirm = staticmethod(lambda parent, n: asked.append(n) or False)
        try:
            keys(self.w, "3", "/", Qt.Key_Return, "200", Qt.Key_Return)
            self.assertEqual(asked, ["200"])
            self.assertIsNotNone(self.w.order_dialog)
            self.assertIsNone(self.st.find(3, 1).order)
            OrderDialog.ask_confirm = staticmethod(lambda parent, n: True)
            keys(self.w, Qt.Key_Return)
            self.assertEqual(self.st.find(3, 1).order.value, 200)
        finally:
            OrderDialog.ask_confirm = old

    def test_enter_opens_basis_dialog_with_default_highlighted(self):
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return)
        b = self.w.basis_dialog
        self.assertIsNotNone(b)
        self.assertIsNone(self.w.order_dialog)
        self.assertTrue(b.buttons["наличные"].isChecked())
        self.assertEqual(b.pump, 3)

    def test_down_enter_opens_order_with_card_basis(self):
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return, Qt.Key_Down, Qt.Key_Return)
        self.assertIsNone(self.w.basis_dialog)
        self.assertEqual(self.w.order_dialog.draft.basis.name, "банковская карта")

    def test_digit_in_basis_dialog_picks_and_confirms(self):
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return, "2")
        self.assertIsNone(self.w.basis_dialog)
        self.assertEqual(self.w.order_dialog.draft.basis.name, self.w.bases[1].name)

    def test_esc_in_basis_dialog_makes_no_order_and_focus_returns(self):
        Qt = self.Qt
        from PySide6.QtCore import QEvent
        self.w.activateWindow()
        keys(self.w, "3", Qt.Key_Return, Qt.Key_Escape)
        self.assertIsNone(self.w.basis_dialog)
        self.assertIsNone(self.w.order_dialog)
        self.assertIsNone(self.st.find(3, 1).order)
        app.sendPostedEvents(None, QEvent.DeferredDelete)       # offscreen: окно активируется после закрытия диалога
        self.w.activateWindow()
        app.processEvents()
        self.assertIs(app.focusWidget(), self.w)

    def test_back_button_returns_to_basis_dialog_same_pump(self):
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return, Qt.Key_Return)
        self.w.order_dialog.btn_back.click()
        self.assertIsNone(self.w.order_dialog)
        self.assertIsNotNone(self.w.basis_dialog)
        self.assertEqual(self.w.basis_dialog.pump, 3)

    def test_double_enter_on_input_makes_one_order(self):
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return, Qt.Key_Return, "1000", Qt.Key_Return, Qt.Key_Return)
        self.assertEqual(self.st.find(3, 1).order.value, 1000)
        self.assertIsNone(self.w.order_dialog)
        self.assertIsNone(self.w.basis_dialog)

    def test_ctrl_f9_works_with_basis_dialog_open(self):
        from PySide6.QtTest import QTest
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return)
        QTest.keyClick(self.w.basis_dialog, Qt.Key_F9, Qt.ControlModifier)
        self.w.wait_idle()
        self.assertEqual(self.st.blocked, set(self.st.pumps()))

    def test_order_button_opens_basis_dialog(self):
        self.w.refresh()
        self.w.panel.btn_order.click()
        self.assertIsNotNone(self.w.basis_dialog)
        self.assertIsNone(self.w.order_dialog)

    def test_start_button_allows(self):
        nz = self.order3()
        self.w.panel.btn_start.click()
        self.w.wait_idle()
        self.st.poll_once()
        self.assertEqual(nz.status.state.name, "AUTHORIZED")


class TwoFuelTests(unittest.TestCase):
    def test_enter_with_error_stays_open(self):
        from PySide6.QtCore import Qt
        st, w = make()
        st.poll_once()                      # ТРК 1: две марки, пистолет не снят
        keys(w, "1", Qt.Key_Return, Qt.Key_Return, "500", Qt.Key_Return)
        self.assertIsNotNone(w.order_dialog)
        self.assertEqual(w.order_dialog.err_label.text(), "Выберите топливо")
        self.assertIsNone(st.find(1, 1).order)
        self.assertIsNone(st.find(1, 2).order)
        w.order_dialog.fuel_buttons["АИ-95"].click()
        keys(w, Qt.Key_Return)
        self.assertIsNone(w.order_dialog)
        self.assertEqual(st.find(1, 2).order.value, 500)
        close_ws(w)

    def test_lifted_nozzle_fixes_fuel(self):
        from PySide6.QtCore import Qt
        st, w = make()
        st.poll_once()
        nz = st.find(1, 2)
        nz.line.emulator.lift(nz.addr)
        st.poll_once()
        keys(w, "1", Qt.Key_Return, Qt.Key_Return, "500", Qt.Key_Return)
        self.assertEqual(nz.order.value, 500)
        self.assertIsNone(st.find(1, 1).order)
        close_ws(w)


class OfflineNozzleTests(unittest.TestCase):
    """Один пистолет ТРК без связи: заказ — только на отвечающие рукава; все без связи — окно не открывается."""

    def test_order_dialog_skips_offline_nozzle(self):
        from PySide6.QtCore import Qt
        from azsfront.protocols.common import State
        st, w = make()
        st.poll_once()
        st.find(1, 1).status.state = State.OFFLINE
        keys(w, "1", Qt.Key_Return, Qt.Key_Return)
        self.assertIsNotNone(w.order_dialog)
        self.assertEqual([(n.pump, n.number) for n in w.order_dialog.nozzles], [(1, 2)])
        self.assertEqual(w.order_dialog.fuel_buttons, {})               # одна марка — выбирать нечего
        keys(w, "500", Qt.Key_Return)
        self.assertEqual(st.find(1, 2).order.value, 500)
        self.assertIsNone(st.find(1, 1).order)
        close_ws(w)

    @staticmethod
    def cut(nz):
        """Обрыв связи с одним рукавом: опрос, «Сброс», останов и суммарники по его адресу падают."""
        drv = nz.line.driver
        for name in ("poll", "cancel", "stop", "totals"):
            def dead(a, *rest, fn=getattr(drv, name)):
                if a == nz.addr:
                    raise OSError("порт не отвечает")
                return fn(a, *rest)
            setattr(drv, name, dead)

    def test_emergency_on_partly_offline_post(self):
        from azsfront.protocols.common import PresetKind, State
        from decimal import Decimal
        st, w = make()
        st.start_mode = "auto"
        st.poll_once()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.VOLUME, Decimal(10))               # заказ отправлен в колонку
        self.cut(nz)
        st.poll_once()
        self.assertEqual((nz.status.state, st.find(1, 2).status.state), (State.OFFLINE, State.IDLE))
        w.select(1)
        w.refresh()
        w.panel.btn_cancel_order.click()
        self.assertIsNotNone(w.emergency_dialog)                    # «Аварийный сброс заказа» работает
        w.emergency_dialog.reject()
        app.processEvents()
        self.assertIsNotNone(nz.order)
        close_ws(w)

    def test_stop_post_reaches_live_nozzle(self):
        from azsfront.protocols.common import PresetKind, State
        from decimal import Decimal
        st, w = make()
        st.start_mode = "auto"
        st.poll_once()
        live = st.find(1, 2)
        st.preset(live, PresetKind.VOLUME, Decimal(30))
        live.line.emulator.lift(live.addr)
        for _ in range(6):
            st.poll_once()
        self.cut(st.find(1, 1))
        st.poll_once()
        self.assertEqual(st.find(1, 1).status.state, State.OFFLINE)
        self.assertIn(live.status.state, (State.FUELING, State.AUTHORIZED))
        st.stop_post(1)
        st.poll_once()
        self.assertNotIn(live.status.state, (State.FUELING, State.AUTHORIZED))
        self.assertIn(1, st.blocked)
        close_ws(w)

    def test_all_offline_blocks_dialog_with_red_message(self):
        from PySide6.QtCore import Qt
        from azsfront.protocols.common import State
        st, w = make()
        st.poll_once()
        for n in (1, 2):
            st.find(1, n).status.state = State.OFFLINE
        keys(w, "1", Qt.Key_Return)
        self.assertIsNone(w.basis_dialog)
        red = {m.key: m.text for m in w.board.active(w.clock())}
        self.assertIn("нет связи", red.get("op:1", ""))
        close_ws(w)


class FixRound1Tests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtCore import Qt
        self.Qt = Qt
        self.st, self.w = make(3)
        self.st.poll_once()

    def tearDown(self):
        close_ws(self.w)

    def keys_to_focus(self, *seq):
        from PySide6.QtTest import QTest
        for k in seq:
            for ch in ([k] if not isinstance(k, str) else k):
                QTest.keyClick(self.w.basis_dialog or self.w.order_dialog or app.focusWidget() or self.w, ch)   # открытое окно заказа активно и получает клавиши
        self.w.wait_idle()

    def test_keys_reach_workstation_after_clicking_basket_and_posts(self):
        from PySide6.QtTest import QTest
        Qt = self.Qt
        self.w.activateWindow()
        self.w.setFocus()
        QTest.mouseClick(self.w.basket.table.viewport(), Qt.LeftButton)
        QTest.mouseClick(self.w.posts.scroll.viewport(), Qt.LeftButton)
        self.assertIs(app.focusWidget(), self.w)
        self.keys_to_focus("3", Qt.Key_Return)
        self.assertIsNotNone(self.w.basis_dialog)
        self.keys_to_focus(Qt.Key_Return)
        self.assertIsNotNone(self.w.order_dialog)
        self.keys_to_focus("1000", Qt.Key_Return)
        self.assertEqual(self.st.find(3, 1).order.value, 1000)

    def test_focus_returns_after_overlay_closes(self):
        self.w.activateWindow()
        self.w.panel.items["Продажи"].click()
        self.w.overlay.close_overlay()
        self.assertIs(app.focusWidget(), self.w)

    def test_basis_chosen_by_click_goes_to_order(self):
        Qt = self.Qt
        other = next(b for b in self.w.bases if not b.default and not b.tech)
        keys(self.w, "3", Qt.Key_Return)
        d = self.w.basis_dialog
        self.assertTrue(d.buttons[self.w.bases[0].name].isChecked())
        d._opened_at -= 1.0
        d.buttons[other.name].click()
        self.assertTrue(d.buttons[other.name].isChecked())
        keys(self.w, Qt.Key_Return, "500", Qt.Key_Return)
        self.assertEqual(self.st.find(3, 1).order.payment, other.name)

    def test_f11_opens_full_tank(self):
        from azsfront.protocols.common import PresetKind
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_F11, Qt.Key_Return)
        self.assertTrue(self.w.order_dialog.draft.full_tank)
        keys(self.w, Qt.Key_Return)
        # наличные: без принятой суммы полный бак не оформляется, окно остаётся с ошибкой
        self.assertIsNotNone(self.w.order_dialog)
        self.assertEqual(self.w.order_dialog.err_label.text(), "Укажите принятую сумму")
        self.assertIsNone(self.st.find(3, 1).order)
        # «Принято» 2000 -> заказ в рублях на принятую сумму
        keys(self.w, "2000", Qt.Key_Return)
        self.assertIsNone(self.w.order_dialog)
        o = self.st.find(3, 1).order
        self.assertEqual((o.kind, o.value, o.accepted), (PresetKind.MONEY, 2000, 2000))

    def test_double_click_on_row_opens_dialog(self):
        from PySide6.QtTest import QTest
        QTest.mouseDClick(self.w.posts.rows[2], self.Qt.LeftButton)
        self.assertIsNotNone(self.w.basis_dialog)
        keys(self.w, self.Qt.Key_Return)
        self.assertIsNotNone(self.w.order_dialog)
        self.assertEqual(self.w.order_dialog.nozzles[0].pump, 2)

    def red(self):
        return {m.key: m.text for m in self.w.board.active(self.w.clock())}

    def test_existing_order_blocks_dialog_with_red_message(self):
        Qt = self.Qt
        keys(self.w, "3", Qt.Key_Return, Qt.Key_Return, "1000", Qt.Key_Return)
        for k in (Qt.Key_Return, Qt.Key_Slash, Qt.Key_F11):
            keys(self.w, k)
            self.assertIsNone(self.w.order_dialog)
            self.assertEqual(self.red().get("op:3"), "ТРК 3: уже есть заказ")
            self.w.board.clear("op:3")

    def test_busy_post_blocks_dialog_with_red_message(self):
        Qt = self.Qt
        from azsfront.protocols.common import State
        nz = self.st.find(2, 1)
        nz.status.state = State.FUELING
        keys(self.w, "2", Qt.Key_Return)
        self.assertIsNone(self.w.order_dialog)
        self.assertIn("колонка занята", self.red().get("op:2", ""))


class MainMenuTests(unittest.TestCase):
    def make(self):
        cfg = default_config()
        st = Station(cfg, _journal())
        m = MainMenu(st, cfg, st.journal, Path(tempfile.gettempdir()) / "nope-config.json")
        self.addCleanup(m.gauges.stop)
        m.resize(1280, 1024)
        m.show()
        return st, m

    def test_main_menu_disabled_items(self):
        st, m = self.make()
        self.assertEqual(list(m.buttons), ["Управление", "Смена", "Администратор", "Настройка", "Пароль", "Выход"])
        self.assertTrue(m.buttons["Пароль"].isEnabled())                # «Пароль» — модуль Пользователи
        self.assertTrue(m.buttons["Администратор"].isEnabled())        # без сессии — как остальные
        for name in ("Управление", "Смена", "Настройка", "Выход"):      # «Смена» — рабочая (модуль Смена)
            self.assertTrue(m.buttons[name].isEnabled())
        self.assertGreaterEqual(m.buttons["Управление"].minimumHeight(), 40)
        m.close()

    def test_exit_returns_to_menu(self):
        st, m = self.make()
        m._show_workstation()
        self.assertTrue(m.workstation.isVisible())
        self.assertFalse(m.menu_page.isVisible())
        m.workstation.exit_requested.emit()
        self.assertTrue(m.menu_page.isVisible())
        self.assertFalse(m.workstation.isVisible())
        m.close()

    def test_close_stops_pool_and_station(self):
        st, m = self.make()
        m._show_workstation()
        st.start()
        m.close()
        with self.assertRaises(RuntimeError):
            m.workstation._pool.submit(lambda: None)
        self.assertTrue(st._stop.is_set())


if __name__ == "__main__":
    unittest.main()
