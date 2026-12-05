"""Раскладка экрана «Управление»: шапка с резервуарами и «Выход», группы кнопок, подписи, корзина с заказом."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QGroupBox, QPushButton  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.messages import Level  # noqa: E402
from azsfront.protocols.common import PresetKind  # noqa: E402
from azsfront.ui import workstation as wsmod  # noqa: E402
from azsfront.ui.postmodel import PostColor  # noqa: E402
from azsfront.ui.sidebar import SIDEBAR_MORE  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.theme import POST_COLORS  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
_journals: list = []


def tearDownModule():
    while _journals:
        _journals.pop().close()


def pumps_config(pumps: int) -> dict:
    cfg = default_config()
    cfg["lines"] = [{
        "name": "Линия 1", "protocol": "topaz20", "port": "emulator", "baudrate": 4800, "bytesize": 7,
        "parity": "E", "stopbits": 2, "currency_decimals": 2, "emulator_flow": "1.5",
        "nozzles": [{"addr": p, "pump": p, "number": 1, "fuel": "АИ-92", "price": "61.50"}
                    for p in range(1, pumps + 1)],
    }]
    return cfg


def make(cfg: dict | None = None, size=(1280, 1024), clock=None):
    cfg = cfg or default_config()
    j = Journal(":memory:")
    _journals.append(j)
    st = Station(cfg, j)
    w = Workstation(st, cfg, j) if clock is None else Workstation(st, cfg, j, clock)
    w.resize(*size)
    w.show()
    app.processEvents()
    return st, w


class HeaderTests(unittest.TestCase):
    def test_no_sidebar_and_exit_under_panel(self):
        st, w = make()
        self.assertFalse(hasattr(w, "sidebar"))
        self.assertIsNone(w.findChild(object, "sidebar"))
        self.assertEqual(w.btn_exit.text(), "Выход")
        self.assertIs(w.btn_exit.parent(), w.panel.extra_box)
        self.assertGreater(w.btn_exit.mapTo(w, w.btn_exit.rect().topLeft()).y(), w.panel.ops_box.mapTo(w, w.panel.ops_box.rect().bottomLeft()).y())
        self.assertGreater(w.btn_exit.mapTo(w, w.btn_exit.rect().topLeft()).x(), w.width() // 2)
        got = []
        w.exit_requested.connect(lambda: got.append(1))
        w.btn_exit.click()
        self.assertEqual(got, [1])
        self.assertTrue(w.isVisible())
        close_ws(w)

    def assert_one_line_header(self, w):
        from azsfront.ui.theme import px
        cy = [x.geometry().center().y() for x in (w.title, w.date_label, w.shift_label)]
        self.assertLessEqual(max(cy) - min(cy), 3, cy)
        self.assertLessEqual(w.title.height(), px(36))
        self.assertGreaterEqual(w.tank_strip.geometry().top(), w.title.geometry().bottom())
        self.assertGreaterEqual(w.tank_strip.width(), w.width() - 30)

    def test_header_one_line_strip_below(self):
        st, w = make()
        self.assertTrue(w.tank_strip.isVisible())
        self.assert_one_line_header(w)
        close_ws(w)

    def test_header_one_line_large_font(self):
        st, w = make()
        w.set_look("light", True)
        self.addCleanup(w.set_look, "light", False)
        app.processEvents()
        self.assert_one_line_header(w)
        close_ws(w)

    def test_title_date_and_no_focus(self):
        st, w = make()
        self.assertEqual(w.title.text(), default_config().get("station", "АЗС"))
        self.assertRegex(w.date_label.text(), r"^\d\d\.\d\d\.\d{4}$")
        self.assertEqual(w.btn_exit.focusPolicy(), Qt.NoFocus)
        self.assertEqual(w.tank_strip.focusPolicy(), Qt.NoFocus)
        self.assertEqual(w.tank_strip.viewport().focusPolicy(), Qt.NoFocus)
        for chip in w.tank_strip.chips:
            self.assertEqual(chip.focusPolicy(), Qt.NoFocus)
        close_ws(w)


class PostRowOrderTests(unittest.TestCase):
    def test_long_order_text_does_not_move_columns(self):
        from azsfront.ui.postmodel import PostView
        from azsfront.ui.posts import PostRow
        row = PostRow(1)
        row.resize(700, 50)
        row.show()
        self.addCleanup(row.hide)
        row.set_view(PostView(1, PostColor.DOSE_SET, order="1 000 ₽", fuel="АИ-92", liters="", amount=""))
        app.processEvents()
        x = row.liters.geometry().left()
        long_ = "1 000 ₽ · пистолет снят · очень длинное пояснение заказа"
        row.set_view(PostView(1, PostColor.DOSE_UP, order=long_, fuel="АИ-92", liters="", amount=""))
        app.processEvents()
        self.assertEqual(row.liters.geometry().left(), x)            # «Литры» не уезжают
        self.assertTrue(row.order.text().endswith("…"))
        self.assertEqual(row.order.toolTip(), long_)


class TankStripTests(unittest.TestCase):
    def strip(self, n: int, width: int = 1000):
        from decimal import Decimal as D
        from azsfront.tanks import TankView
        from azsfront.ui.tankstrip import TankStrip
        s = TankStrip()
        s.resize(width, s.height())
        s.show()
        s.set_views([TankView(i, "АИ-92", D(6500), D(3000), 0.5, False) for i in range(1, n + 1)])
        for _ in range(3):                              # ширина блоков, затем диапазон прокрутки
            app.processEvents()
        self.addCleanup(s.hide)
        return s

    def test_five_fit_without_scroll(self):
        s = self.strip(5)
        self.assertEqual(s.horizontalScrollBar().maximum(), 0)
        widths = [c.width() for c in s.chips]
        self.assertLessEqual(max(widths) - min(widths), 2)
        self.assertLessEqual(sum(widths), 1000)

    def test_strip_is_framed_panel(self):
        s = self.strip(3)
        c = s.chips[0]
        top_left = c.mapTo(s, c.rect().topLeft())
        self.assertGreaterEqual(top_left.y(), 4)                    # отступ сверху: полоса — отдельная панель
        self.assertGreaterEqual(top_left.x(), 4)
        self.assertGreaterEqual(s.height() - (top_left.y() + c.height()), 4)
        self.assertIn("QScrollArea#tankstrip", app.styleSheet() + s.styleSheet())

    def test_six_no_scroll(self):
        s = self.strip(6, width=1280)                   # макет: шесть резервуаров на всю ширину, без прокрутки
        self.assertEqual(s.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        from azsfront.ui.tankstrip import strip_height
        self.assertGreaterEqual(s.viewport().height(), strip_height())

    def test_cards_fixed_width(self):
        from azsfront.ui.tankstrip import CARD_WIDTH
        s3 = self.strip(3)
        self.assertEqual({c.width() for c in s3.chips}, {theme.px(CARD_WIDTH)})    # не тянутся по ширине окна

    def test_demo_config_three_chips(self):
        st, w = make()
        self.assertEqual(len(w.tank_strip.chips), 3)
        for chip in w.tank_strip.chips:
            self.assertIn("к приёму", chip.text())
        self.assertIn("АИ-92", w.tank_strip.chips[0].text())
        self.assertEqual(w.tank_strip.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        close_ws(w)

    def test_low_chip_yellow_no_message(self):
        cfg = default_config()
        cfg["tanks"][0]["low"] = 7000                  # остаток 6500 — мало
        st, w = make(cfg)
        w.tick()
        low, ok = w.tank_strip.chips[0], w.tank_strip.chips[1]
        self.assertIn(theme.tok("tank-crit-br"), low.styleSheet())      # мало — красная рамка карточки
        self.assertNotIn(theme.tok("tank-crit-br"), ok.styleSheet())
        self.assertFalse(any(m.key == "tank_low:1" for m in w.board.history()))     # оператору — только критические
        close_ws(w)

    def test_chip_click_opens_details_item(self):
        st, w = make()
        got = []
        w.open_page = got.append
        w.tank_strip.chips[0].click()
        self.assertEqual(got, ["Резервуары подробно"])
        close_ws(w)

    def test_bad_tank_config_does_not_crash(self):
        cfg = default_config()
        cfg["tanks"] = [{"number": 1, "fuel": "АИ-92"}]        # нет ёмкости и остатка
        st, w = make(cfg)
        w.tick()
        self.assertEqual(w.tank_strip.error_label.text(), "Резервуары: ошибка в настройках")
        self.assertEqual(w.tank_strip.chips, [])
        msgs = [m for m in w.board.active(w.clock()) if m.key == "tanks"]
        self.assertEqual([m.level for m in msgs], [Level.YELLOW])
        close_ws(w)

    def test_no_tanks_in_config_hides_strip(self):
        cfg = pumps_config(3)
        del cfg["tanks"]
        st, w = make(cfg)
        self.assertFalse(w.tank_strip.isVisible())
        close_ws(w)

    def test_refresh_at_most_every_five_seconds_and_after_fill(self):
        now = [100.0]
        calls = []
        real = wsmod.tank_views

        def counting(*a, **k):
            calls.append(1)
            return real(*a, **k)
        wsmod.tank_views = counting
        try:
            st, w = make(clock=lambda: now[0])
            base = len(calls)
            self.assertGreaterEqual(base, 1)
            for t in (101.0, 102.0, 104.9):
                now[0] = t
                w.tick()
            self.assertEqual(len(calls), base)
            now[0] = 105.5
            w.tick()
            self.assertEqual(len(calls), base + 1)
            w._on_event("fill", None)
            now[0] = 106.0
            w.tick()
            self.assertEqual(len(calls), base + 2)
            close_ws(w)
        finally:
            wsmod.tank_views = real


class TankNotifyTests(unittest.TestCase):
    def test_low_never_notifies_operator(self):
        cfg = default_config()
        cfg["tanks"][0]["low"] = 7000
        now = [100.0]
        st, w = make(cfg, clock=lambda: now[0])
        for _ in range(30):
            now[0] += 1.0
            w.tick()
        self.assertEqual([m for m in w.board.history() if m.key == "tank_low:1"], [])
        self.assertIn(theme.tok("tank-crit-br"), w.tank_strip.chips[0].styleSheet())
        close_ws(w)

    def test_error_in_tanks_is_red_message(self):
        cfg = default_config()
        now = [100.0]
        st, w = make(cfg, clock=lambda: now[0])
        cfg["tanks"] = [{"number": 1, "fuel": "АИ-92"}]
        now[0] += 6.0
        w.tick()
        self.assertIn("tanks", [m.key for m in w.board.active(now[0])])
        close_ws(w)


class PanelTests(unittest.TestCase):
    def test_groups_present(self):
        st, w = make()
        titles = [g.title() for g in w.panel.findChildren(QGroupBox)]
        for t in ("Заказ", "Последняя продажа", "Операции ТРК 1", "Все ТРК", "Дополнительно"):
            self.assertIn(t, titles)
        self.assertNotIn("Имитатор", titles)            # кнопки крана — малыми в «Дополнительно», не своей группой
        self.assertIs(w.panel.btn_lift.parent(), w.panel.extra_box)
        w.select(2)
        self.assertIn("Операции ТРК 2", [g.title() for g in w.panel.findChildren(QGroupBox)])
        close_ws(w)

    def test_extra_group_tiles(self):
        from azsfront.ui.sidebar import not_ready_tip
        st, w = make()
        p = w.panel
        self.assertEqual(p.btn_sales.text(), "Продажи")
        self.assertEqual(p.btn_more.text(), "Ещё")
        self.assertEqual(list(p.tiles.items), ["Статистика смены", "Инкассация", "Магазин"] + SIDEBAR_MORE)
        for n in ("Магазин",):
            a = p.items[n]
            self.assertFalse(a.isEnabled())
            self.assertEqual(a.toolTip(), not_ready_tip(n))
        self.assertTrue(p.items["Калькулятор"].isEnabled())
        self.assertIn("Касса", p.items["Возмещение ущерба"].toolTip())
        close_ws(w)

    def test_sales_opens_overlay_and_signal(self):
        st, w = make()
        got = []
        w.panel.page_requested.connect(got.append)
        w.panel.btn_sales.click()
        app.processEvents()
        self.assertEqual(got, ["Продажи"])
        self.assertTrue(w.overlay.isVisible())
        w.overlay.close_overlay()
        close_ws(w)

    def test_all_buttons_no_focus(self):
        st, w = make()
        for b in w.findChildren(QPushButton):
            if not w.overlay.isAncestorOf(b):
                self.assertEqual(b.focusPolicy(), Qt.NoFocus, b.text())
        close_ws(w)


class PostListTests(unittest.TestCase):
    def test_captions(self):
        st, w = make()
        self.assertEqual(w.posts.captions, [])          # в макете подписей столбцов нет
        self.assertFalse(w.posts.captions_visible())
        self.assertFalse(w.overlay.strip.captions_visible())
        close_ws(w)

    def test_disabled_post_is_grey(self):
        bg, fg = POST_COLORS[PostColor.DISABLED]
        r, g, b, _a = theme.rgba(theme.solid(bg, theme.THEMES["light"]["surface"]))
        self.assertLess(max(r, g, b) - min(r, g, b), 16)
        st, w = make()
        st.disable(1)
        w.refresh()
        self.assertEqual(w.posts.view_of(1).color, PostColor.DISABLED)
        close_ws(w)

    def test_ten_posts_no_scroll_and_basket_two_rows(self):
        st, w = make(pumps_config(10))
        self.assertFalse(w.posts.scroll_visible())
        self.assertGreaterEqual(w.basket.height(), w.basket.minimumHeight())
        t = w.basket.table
        need = t.horizontalHeader().height() + 2 * t.verticalHeader().defaultSectionSize()
        self.assertGreaterEqual(t.viewport().height() + t.horizontalHeader().height(), need)
        self.assertGreaterEqual(w.cart.geometry().top(), w.trk_block.geometry().bottom())
        close_ws(w)

    def test_basket_gets_the_rest_of_height(self):
        st, w = make(pumps_config(3))
        # макет: строки ТРК делят высоту колонки поровну, корзина — своей высоты под ними
        self.assertGreater(w.posts.height(), w.basket.height())
        self.assertGreaterEqual(w.basket.height(), w.basket.minimumHeight())
        close_ws(w)


class BasketOrderTests(unittest.TestCase):
    def _cells(self, w, r=0):
        t = w.basket.table
        return [t.item(r, c).text() for c in range(4)]

    def test_held_money_order_shows_liters(self):
        st, w = make()
        st.poll_once()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(1000))
        self.assertTrue(nz.order.held)
        w.select(1)
        w.refresh()
        self.assertEqual(self._cells(w), ["АИ-92 (ТРК 1)", "61,50", "16,26", "1 000,00"])
        self.assertIn("наличные", w.basket.head.text())
        self.assertIn("1 000,00", w.basket.total.text())
        self.assertEqual(w.basket.head.text(), "Корзина ТРК 1 · наличные")
        w.select(3)                                   # пост без заказа
        self.assertEqual(self._cells(w), ["", "", "", ""])
        self.assertEqual(w.basket.head.text(), "Корзина")
        w.select(1)
        self.assertEqual(self._cells(w)[2], "16,26")
        close_ws(w)

    def test_volume_and_full(self):
        st, w = make()
        st.poll_once()
        st.preset(st.find(1, 1), PresetKind.VOLUME, Decimal(10))
        st.preset(st.find(2, 1), PresetKind.FULL, Decimal(0))
        w.select(1)
        w.refresh()
        self.assertEqual(self._cells(w), ["АИ-92 (ТРК 1)", "61,50", "10,00", "615,00"])
        w.select(2)
        self.assertEqual(self._cells(w), ["АИ-92 (ТРК 2)", "61,50", "полный", "—"])
        self.assertEqual(w.basket.total.text(), "Итого: —")
        close_ws(w)

    def test_basket_updates_on_event(self):
        st, w = make()
        st.poll_once()
        w.select(1)
        self.assertEqual(self._cells(w), ["", "", "", ""])
        st.preset(st.find(1, 1), PresetKind.MONEY, Decimal(500))
        w._dirty = True
        w.tick()
        self.assertEqual(self._cells(w)[3], "500,00")
        close_ws(w)


if __name__ == "__main__":
    unittest.main()
