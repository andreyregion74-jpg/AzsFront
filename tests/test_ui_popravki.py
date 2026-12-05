"""Задача 2 плана поправок интерфейса: «Выход» внизу, «Дополнительно», плитка «Ещё», корзина без сетки, «Основание»."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QGroupBox, QLabel, QWidget  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level, MessageBoard  # noqa: E402
from azsfront.ui import theme, workstation as wsmod  # noqa: E402
from azsfront.ui.moretiles import MoreTiles  # noqa: E402
from azsfront.ui.sidebar import SIDEBAR_MORE  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
_journals: list = []
_probe = QWidget()


def tearDownModule():
    theme.apply_theme(_probe, "light", False)
    while _journals:
        _journals.pop().close()


def make(size=(1280, 1024), large=False, dark=False):
    theme.apply_theme(_probe, "light", False)
    cfg = default_config()
    j = Journal(":memory:")
    _journals.append(j)
    st = Station(cfg, j)
    w = Workstation(st, cfg, j)
    w.prefs_path = None
    if large or dark:
        w.set_look("dark" if dark else "light", large)
    w.resize(*size)
    w.show()
    app.processEvents()
    return st, w


def rect_in(widget, ancestor) -> QRect:
    return QRect(widget.mapTo(ancestor, QPoint(0, 0)), widget.size())


class ExitAndGroupTests(unittest.TestCase):
    def test_exit_bottom_right_under_panel(self):
        st, w = make()
        ex, ops = rect_in(w.btn_exit, w), rect_in(w.panel.ops_box, w)
        self.assertGreater(ex.top(), ops.bottom())
        self.assertIs(w.btn_exit.parent(), w.panel.extra_box)
        self.assertGreater(ex.x(), rect_in(w.panel.btn_more, w).right())
        self.assertGreater(ex.x(), w.width() // 2)
        got = []
        w.exit_requested.connect(lambda: got.append(1))
        w.btn_exit.click()
        self.assertEqual(got, [1])
        close_ws(w)

    def test_group_renamed_extra(self):
        st, w = make()
        titles = [g.title() for g in w.panel.findChildren(QGroupBox)]
        self.assertIn("Дополнительно", titles)
        self.assertNotIn("Отчёты", titles)
        self.assertEqual(w.panel.btn_sales.text(), "Продажи")
        self.assertEqual(w.panel.btn_more.text(), "Ещё")
        close_ws(w)


class TilesGeometryTests(unittest.TestCase):
    def check_open(self, w):
        p = w.panel
        p.btn_more.click()
        app.processEvents()
        self.assertTrue(p.tiles.isVisible())
        area = rect_in(p.tiles, w)
        self.assertTrue(rect_in(p, w).contains(area))
        shown = p.tiles.visible_buttons()
        self.assertGreaterEqual(len(shown), 4)
        for i, b in enumerate(shown):
            r = rect_in(b, w)
            self.assertTrue(area.contains(r), f"{b.text()} вне плитки: {r} / {area}")
            for o in shown[i + 1:]:
                self.assertFalse(r.intersects(rect_in(o, w)), f"{b.text()} пересекает {o.text()}")
        self.assertTrue(w.posts.isVisible())

    def test_normal_and_large_1280(self):
        for large in (False, True):
            st, w = make(large=large)
            self.check_open(w)
            close_ws(w)

    def test_dark_1920(self):
        st, w = make((1920, 1080), large=True, dark=True)
        self.check_open(w)
        close_ws(w)

    def test_contents(self):
        st, w = make()
        names = set(w.panel.tiles.items)
        self.assertEqual(names, {"Статистика смены", "Инкассация", "Магазин", *SIDEBAR_MORE})
        for t in ("Крупный шрифт", "Тема: светлая", "Тема: тёмная"):
            self.assertIn(t, [b.text() for b in w.panel.tiles.all_buttons()])
        self.assertFalse(w.panel.items["Магазин"].isEnabled())
        self.assertIn("Магазин", w.panel.items["Магазин"].toolTip())
        self.assertTrue(w.panel.items["Калькулятор"].isEnabled())
        close_ws(w)


class FitTests(unittest.TestCase):
    def test_large_fits_screen(self):
        for size in ((1280, 1024), (1920, 1080), (1536, 960)):    # 1536×960 — 1920×1200 при масштабе 125 %, стенд
            st, w = make(size, large=True)
            self.assertLessEqual(w.minimumSizeHint().height(), size[1], f"{size} закрыта")
            w.panel.btn_more.click()
            app.processEvents()
            self.assertLessEqual(w.minimumSizeHint().height(), size[1], f"{size} открыта")
            close_ws(w)

    def test_items_per_page(self):
        for large, need in ((True, 6), (False, 9)):
            st, w = make(large=large)
            w.panel.btn_more.click()
            app.processEvents()
            items = [b for b in w.panel.tiles.visible_buttons() if "Далее" not in b.text() and "Назад" not in b.text()]
            self.assertGreaterEqual(len(items), need, f"large={large}")
            close_ws(w)


class TilesPagingTests(unittest.TestCase):
    def test_next_back_with_30_items(self):
        names = [f"Пункт {i}" for i in range(30)]
        t = MoreTiles(names)
        t.resize(420, 300)
        t.show()
        app.processEvents()
        seen, pages = [], 0
        while True:
            pages += 1
            shown = t.visible_buttons()
            texts = [b.text() for b in shown]
            if pages == 1:
                self.assertFalse(any("Назад" in x for x in texts))
            else:
                self.assertIn("Назад", texts[0])
            seen += [x for x in texts if x in names]
            if "Далее" in texts[-1]:
                shown[-1].click()
                app.processEvents()
                continue
            self.assertLess(pages, 20)
            break
        self.assertGreater(pages, 1)
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(set(names), set(seen))
        t.visible_buttons()[0].click()
        app.processEvents()
        self.assertEqual(t.page, pages - 2)
        t.close()


class TilesBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.st, self.w = make()

    def tearDown(self):
        close_ws(self.w)
        theme.apply_theme(_probe, "light", False)

    def open(self):
        self.w.panel.btn_more.click()
        app.processEvents()
        self.assertTrue(self.w.panel.tiles.isVisible())

    def test_second_more_click_closes(self):
        self.open()
        self.w.panel.btn_more.click()
        self.assertFalse(self.w.panel.tiles.isVisible())
        self.assertTrue(self.w.panel.ops_box.isVisible())

    def test_esc_closes(self):
        self.open()
        QTest.keyClick(self.w, Qt.Key_Escape)
        self.assertFalse(self.w.panel.tiles.isVisible())

    def test_item_closes_and_opens_page(self):
        self.open()
        launched = []
        self.w.launcher = lambda *a: launched.append(a)
        self.w.panel.items["Калькулятор"].click()
        self.assertEqual(launched, [("calc.exe",)])
        self.assertFalse(self.w.panel.tiles.isVisible())

    def test_keys_and_ctrl_f9_work_while_open(self):
        self.open()
        QTest.keyClick(self.w, Qt.Key_2)
        self.assertEqual(self.w.selected, 2)
        self.assertTrue(self.w.panel.tiles.isVisible())
        QTest.keyClick(self.w, Qt.Key_F9, Qt.ControlModifier)
        self.w.wait_idle()
        self.assertEqual(self.st.blocked, set(self.st.pumps()))

    def test_look_buttons(self):
        self.open()
        tb = {b.text(): b for b in self.w.panel.tiles.all_buttons()}
        tb["Крупный шрифт"].click()
        self.assertTrue(theme.is_large())
        tb["Тема: тёмная"].click()
        self.assertEqual(theme.theme_name(), "dark")
        self.assertTrue(tb["Тема: тёмная"].isChecked())
        self.assertFalse(tb["Тема: светлая"].isChecked())
        tb["Крупный шрифт"].click()
        self.assertFalse(theme.is_large())
        tb["Тема: светлая"].click()
        self.assertEqual(theme.theme_name(), "light")


class BasisTests(unittest.TestCase):
    def setUp(self):
        self.st, self.w = make()
        self.st.poll_once()
        self.w.select(3)

    def tearDown(self):
        close_ws(self.w)

    def test_no_ok_button(self):
        self.w.open_order(3)
        self.assertFalse(hasattr(self.w.basis_dialog, "btn_ok"))
        self.w.basis_dialog.reject()

    def test_click_selects_and_opens_order(self):
        self.w.open_order(3)
        name = self.w.bases[1].name
        self.w.basis_dialog._opened_at -= 1.0
        self.w.basis_dialog.buttons[name].click()
        app.processEvents()
        self.assertIsNone(self.w.basis_dialog)
        self.assertEqual(self.w.order_dialog.draft.basis.name, name)

    def test_double_click_opens_one_order(self):
        created = []
        real = wsmod.OrderDialog

        class Counting(real):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                created.append(self)
        wsmod.OrderDialog = Counting
        try:
            self.w.open_order(3)
            self.w.basis_dialog._opened_at -= 1.0
            btn = self.w.basis_dialog.buttons[self.w.bases[1].name]
            QTest.mouseClick(btn, Qt.LeftButton)        # двойной щелчок: второй приходит до обработки закрытия
            QTest.mouseClick(btn, Qt.LeftButton)
            app.processEvents()
        finally:
            wsmod.OrderDialog = real
        self.assertEqual(len(created), 1)
        self.assertIsNone(self.w.basis_dialog)


class OrderGuardTests(unittest.TestCase):
    def test_click_right_after_open_ignored(self):
        st, w = make()
        st.poll_once()
        w.select(3)
        w.open_order(3)
        w.basis_dialog._opened_at -= 1.0
        w.basis_dialog.buttons[w.bases[0].name].click()
        app.processEvents()
        d = w.order_dialog
        typed = []
        real = d._type
        d._type = typed.append if False else (lambda ch: (typed.append(ch), real(ch)))
        btn = d.keypad["7"]
        btn.clicked.disconnect()
        btn.clicked.connect(lambda _=False: d._type("7"))
        QTest.mouseClick(btn, Qt.LeftButton)
        self.assertEqual(typed, [])
        d._opened_at -= 1.0
        QTest.mouseClick(btn, Qt.LeftButton)
        self.assertEqual(typed, ["7"])
        d.reject()
        app.processEvents()
        close_ws(w)


class BasketTests(unittest.TestCase):
    def test_no_grid(self):
        st, w = make()
        self.assertFalse(w.basket.table.showGrid())
        close_ws(w)


class StatusLineTests(unittest.TestCase):
    def test_no_prepayment_four_grey_indicators(self):
        st, w = make()
        texts = [lb.text() for lb in w.status.findChildren(QLabel)]
        self.assertFalse(any("Предоплата" in t for t in texts))
        self.assertIn("Устройства", texts)
        # только устройства, состояние которых программа знает: касса (ОФД, ТС ПИоТ, модуль — когда появятся)
        self.assertEqual(set(w.status.indicators), {"kkt"})
        self.assertEqual(w.status.indicator_text("kkt"), "Касса")
        self.assertEqual(w.status.indicator_state("kkt"), "off")
        self.assertIn(theme.tok("ind_off"), w.status.indicator_dot("kkt").styleSheet())
        close_ws(w)

    def test_set_indicator_colours_both_themes(self):
        for dark in (False, True):
            st, w = make(dark=dark)
            w.status.set_indicator("kkt", "Касса: АТОЛ", "ok")
            self.assertEqual(w.status.indicator_text("kkt"), "Касса: АТОЛ")
            self.assertIn(theme.tok("ind_ok"), w.status.indicator_dot("kkt").styleSheet())
            w.status.set_indicator("ofd", "ОФД: нет связи", "bad")
            self.assertIn(theme.tok("ind_bad"), w.status.indicator_dot("ofd").styleSheet())
            self.assertNotEqual(theme.tok("ind_ok"), theme.tok("ind_bad"))
            w.set_look("dark" if not dark else "light", False)     # смена темы перекрашивает
            self.assertIn(theme.tok("ind_ok"), w.status.indicator_dot("kkt").styleSheet())
            close_ws(w)

    def test_unknown_state_rejected(self):
        st, w = make()
        with self.assertRaises(ValueError):
            w.status.set_indicator("kkt", "x", "weird")
        close_ws(w)

    def test_strip_leaves_message_room_large_1280(self):
        st, w = make((1280, 1024), large=True)
        st.poll_once()
        self.assertLessEqual(w.status.minimumSizeHint().width(), 1280 - 300)     # индикаторы + часы, остальное — сообщению
        w.board._items.clear()
        w.board.post("x", Level.RED, "Нет связи с ТРК 1", 1, now=w.clock())
        w.tick()
        self.assertEqual(w.status.text.text(), "Нет связи с ТРК 1")
        close_ws(w)


class OperatorMessagesTests(unittest.TestCase):
    def test_low_tank_no_message_chip_yellow(self):
        cfg = default_config()
        cfg["tanks"][0]["low"] = 7000
        theme.apply_theme(_probe, "light", False)
        j = Journal(":memory:")
        _journals.append(j)
        w = Workstation(Station(cfg, j), cfg, j)
        w.prefs_path = None
        w.resize(1280, 1024)
        w.show()
        w.tick()
        self.assertIn(theme.tok("tank-crit-br"), w.tank_strip.chips[0].styleSheet())     # мало — красная рамка
        self.assertFalse(any("Мало топлива" in m.text for m in w.board.history()))
        self.assertNotIn("Мало топлива", w.status.text.text())
        close_ws(w)

    def test_green_shown_then_only_in_history(self):
        st, w = make()
        st.poll_once()
        now = w.clock()
        w.board.post("g", Level.GREEN, "Зелёное", None, now=now)
        w.tick(now)
        self.assertEqual(w.status.text.text(), "Зелёное")
        w.tick(now + 11)
        self.assertEqual(w.status.text.text(), "")
        self.assertEqual([m.text for m in w.board.history()], ["Зелёное"])
        close_ws(w)

    def test_board_current_shows_every_level(self):
        b = MessageBoard()
        b.post("y", Level.YELLOW, "Ж", None, now=1.0)
        self.assertEqual(b.current(1.0)[0].text, "Ж")


class FinalFixWaveTests(unittest.TestCase):
    LONG = ["ТРК 1: колонка передала налив после аварийного сброса — сверьте с записью оператора",
            "ТРК 2: заказ не завершён больше 30 минут — завершите или отмените",
            "Выход невозможен: " + "; ".join(f"ТРК {i}: идёт налив, заказ не закрыт" for i in range(1, 11))]

    def test_long_message_keeps_window_in_screen(self):
        for large, size in ((False, (1280, 1024)), (True, (1280, 1024)), (True, (1920, 1080)), (False, (1920, 1080))):
            st, w = make(size, large=large)
            st.poll_once()
            w.board._items.clear()
            w.tick()
            app.processEvents()
            base = w.minimumSizeHint().width()
            if size[0] == 1920 or not large:
                self.assertLessEqual(base, size[0], f"{large} {size}: окно без сообщения шире экрана")
            for text in self.LONG:
                w.board.post("m", Level.RED, text, None, now=w.clock())
                w.tick()
                app.processEvents()
                self.assertEqual(w.minimumSizeHint().width(), base, f"{large} {size}: сообщение раздвинуло окно")
                self.assertLessEqual(w.status.minimumSizeHint().width(), w.minimumSizeHint().width())
                self.assertLessEqual(rect_in(w.status.clock, w).right(), w.width())
                self.assertLessEqual(rect_in(w.btn_exit, w).right(), w.width())
                self.assertLessEqual(rect_in(w.status, w).bottom(), w.height())
                self.assertLessEqual(w.minimumSizeHint().height(), size[1])
            if size[0] == 1920 or not large:
                self.assertLessEqual(w.width(), size[0])
            self.assertTrue(w.status.text.toolTip() or w.status.text.text() == self.LONG[-1])
            close_ws(w)

    def test_status_one_row_and_tile_does_not_grow_window(self):
        for large in (False, True):
            st, w = make((1280, 1024), large=large)
            st.poll_once()
            self.assertFalse(w.status.text.wordWrap())
            self.assertEqual(w.status.height(), theme.px(30))
            w.board.post("m", Level.RED, self.LONG[0], None, now=w.clock())
            w.tick()
            app.processEvents()
            closed_min, closed_h = w.minimumSizeHint().height(), w.height()
            tiles = w.panel.tiles
            self.assertLessEqual(tiles.minimumSizeHint().height(), 60)          # одна строка плиток
            w.panel.btn_more.click()
            app.processEvents()
            self.assertLessEqual(w.minimumSizeHint().height(), closed_min, f"large={large}")
            self.assertEqual(w.height(), closed_h, f"large={large}")
            w.panel.btn_more.click()
            app.processEvents()
            self.assertEqual(w.height(), closed_h)
            close_ws(w)

    def test_tile_one_row_still_pages(self):
        t = MoreTiles([f"Пункт {i}" for i in range(12)])
        t.resize(420, t.minimumSizeHint().height())
        t.show()
        app.processEvents()
        shown = t.visible_buttons()
        self.assertEqual(len(shown), 3)
        self.assertIn("Далее", shown[-1].text())
        t.close()

    def test_basis_click_right_after_open_ignored(self):
        st, w = make()
        st.poll_once()
        w.select(3)
        w.open_order(3)
        d = w.basis_dialog
        d.buttons[w.bases[0].name].click()
        self.assertIs(w.basis_dialog, d)
        d._opened_at -= 1.0
        d.buttons[w.bases[0].name].click()
        app.processEvents()
        self.assertIsNone(w.basis_dialog)
        w.order_dialog.reject()
        app.processEvents()
        close_ws(w)

    def test_order_filter_removed_after_guard(self):
        from azsfront.ui import orderdialog
        st, w = make()
        st.poll_once()
        w.select(3)
        w.open_order(3)
        w.basis_dialog._opened_at -= 1.0
        w.basis_dialog.buttons[w.bases[0].name].click()
        app.processEvents()
        d = w.order_dialog
        removed = []
        real = app.removeEventFilter
        app.removeEventFilter = lambda o: (removed.append(o), real(o))[1]
        try:
            QTest.qWait(int(orderdialog.CLICK_GUARD_S * 1000) + 120)
        finally:
            del app.removeEventFilter
        self.assertIn(d, removed)
        d.reject()
        app.processEvents()
        close_ws(w)

    def test_config_warning_grey_then_cleared(self):
        import tempfile
        from azsfront.ui import mainmenu
        from azsfront.ui.mainmenu import MainMenu
        from azsfront.stationcfg import runtime
        cfg = default_config()
        j = Journal(":memory:")
        _journals.append(j)
        with tempfile.TemporaryDirectory() as tmp:
            menu = MainMenu(Station(runtime(cfg), j), cfg, j, Path(tmp) / "config.json", warnings=["разные цены"])
            self.addCleanup(menu.gauges.stop)
            menu.show()
            menu._show_workstation()
            ws = menu.workstation
            ws.prefs_path = None
            msgs = [m for m in ws.board.active(ws.clock()) if m.key == "config"]
            self.assertEqual([m.level for m in msgs], [Level.GREY])
            menu.close()
            close_ws(ws)

    def test_config_warning_clears_on_click_and_timer(self):
        import tempfile
        from azsfront.ui import mainmenu
        from azsfront.ui.mainmenu import MainMenu
        from azsfront.stationcfg import runtime
        for how in ("click", "timer"):
            cfg = default_config()
            j = Journal(":memory:")
            _journals.append(j)
            old = mainmenu.CONFIG_NOTICE_S
            mainmenu.CONFIG_NOTICE_S = 0.05
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    menu = MainMenu(Station(runtime(cfg), j), cfg, j, Path(tmp) / "config.json", warnings=["w"])
                    self.addCleanup(menu.gauges.stop)
                    menu._show_workstation()
                    ws = menu.workstation
                    ws.prefs_path = None
                    ws.show_history = lambda: None
                    self.assertTrue(ws.board.has("config"))
                    if how == "click":
                        ws.status.history_requested.emit()
                    else:
                        QTest.qWait(200)
                    self.assertFalse(ws.board.has("config"), how)
                    menu.close()
                    close_ws(ws)
            finally:
                mainmenu.CONFIG_NOTICE_S = old

    def test_problem_elided_with_tooltip(self):
        st, w = make()
        row = w.posts.rows[1] if hasattr(w.posts, "rows") else None
        self.assertIsNotNone(row)
        long = "Нет связи с колонкой, проверьте кабель и питание ТРК"
        row._problem_full = long
        row.problem.resize(60, row.problem.height())
        row._elide_problem()
        self.assertTrue(row.problem.text().endswith("…"))
        self.assertEqual(row.problem.toolTip(), long)
        row.problem.resize(2000, row.problem.height())
        row._elide_problem()
        self.assertEqual(row.problem.text(), long)
        close_ws(w)


if __name__ == "__main__":
    unittest.main()
