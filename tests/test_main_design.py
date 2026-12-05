"""Главное окно по макетам (светлый v7, тёмный dark_v2) и спецификации «АРМ оператора АЗС»: токены, 9 состояний ТРК,
выбранная ТРК, каркас 50/50 без прокрутки в 1280×720, резервуары, статусбар, иерархия кнопок, смена темы на лету."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QWidget  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.tanks import TankView  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.postmodel import BADGES, TRK_STATE_OF, PostColor, PostView  # noqa: E402
from azsfront.ui.posts import PostRow  # noqa: E402
from azsfront.ui.tankstrip import card_rows, fill_token, no_data  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
_probe = QWidget()

SPEC_TOKENS = ("bg", "surface", "surface-alt", "border", "text", "text-muted", "accent",
               "trk-free", "trk-ready", "trk-fill", "trk-gun", "trk-underfill", "trk-alarm", "trk-nosignal",
               "trk-locked", "tank-ok", "tank-mid", "tank-crit", "tank-track", "tank-nodata",
               "btn-primary", "btn-primary-br", "btn-danger-br", "btn-danger-bg", "btn-neutral", "btn-hover")


def nine_pumps() -> dict:
    cfg = default_config()
    line = cfg["lines"][0]
    line["nozzles"] = [{"addr": i, "pump": i, "number": 1, "fuel": "АИ-92", "price": "61.50"} for i in range(1, 10)]
    cfg["lines"] = [line]
    return cfg


def make_ws(cfg=None, size=(1280, 720)):
    cfg = cfg or nine_pumps()
    journal = Journal(":memory:")
    st = Station(cfg, journal)
    w = Workstation(st, cfg, journal)
    w.prefs_path = None
    w.resize(*size)
    w.show()
    app.processEvents()
    return w


class TokenTests(unittest.TestCase):
    def test_spec_token_names_in_both_themes(self):
        for name, t in theme.THEMES.items():
            for key in SPEC_TOKENS:
                self.assertIn(key, t, f"{name}: нет токена {key}")
        self.assertEqual(set(theme.THEMES["light"]), set(theme.THEMES["dark"]))

    def test_spec_values_taken_verbatim(self):
        light, dark = theme.THEMES["light"], theme.THEMES["dark"]
        self.assertEqual(light["trk-nosignal"], "rgba(23,25,28,.82)")
        self.assertEqual(light["trk-underfill"], "rgba(31,107,69,.38)")     # насыщеннее спецификации — по замечанию пользователя
        self.assertEqual(light["trk-selected"], "#0e9f6e")
        self.assertEqual(dark["trk-selected"], "#1f7a52")
        self.assertEqual(dark["bg"], "#12161b")
        self.assertEqual(light["accent"], "#1e6de5")

    def test_underfill_is_dark_green_not_fill_green(self):
        for t in theme.THEMES.values():
            self.assertNotEqual(t["trk-underfill"], t["trk-fill"])


class StateTests(unittest.TestCase):
    def test_nine_states_with_badges(self):
        self.assertEqual(set(TRK_STATE_OF.values()), set(BADGES))
        self.assertEqual(len(BADGES), 9)
        self.assertEqual(set(TRK_STATE_OF), set(PostColor))
        self.assertEqual(set(theme.TRK_FILL), set(BADGES))

    def test_mapping_of_model_states(self):
        self.assertEqual(TRK_STATE_OF[PostColor.DOSE_SET], "ready")
        self.assertEqual(TRK_STATE_OF[PostColor.DOSE_UP], "ready")
        self.assertEqual(TRK_STATE_OF[PostColor.WRONG_FUEL], "alarm")
        self.assertEqual(TRK_STATE_OF[PostColor.FAULT], "alarm")
        self.assertEqual(TRK_STATE_OF[PostColor.DISABLED], "disabled")
        self.assertEqual(BADGES["disabled"], "Отключена")

    def test_rows_painted_by_state_tokens(self):
        theme.apply_theme(_probe, "light", False)
        for color, state in TRK_STATE_OF.items():
            row = PostRow(1)
            row.set_view(PostView(pump=1, color=color, fuel="АИ-92"))
            self.assertIn(theme.tok(theme.TRK_FILL[state]), row.styleSheet(), color)
            self.assertEqual(row.badge.text(), BADGES[state])

    def test_no_signal_row_has_white_text(self):
        for name in ("light", "dark"):
            theme.apply_theme(_probe, name, False)
            row = PostRow(1)
            row.set_view(PostView(pump=1, color=PostColor.OFFLINE, fuel="АИ-92"))
            self.assertIn(f"color:{theme.tok('trk-nosignal-text')}", row.styleSheet())
            self.assertEqual(theme.tok("trk-nosignal-text"), "#ffffff")
        theme.apply_theme(_probe, "light", False)

    def test_selected_row_frame_only(self):
        theme.apply_theme(_probe, "light", False)
        row = PostRow(1)
        row.selected = True
        row.set_view(PostView(pump=1, color=PostColor.IDLE, fuel="АИ-92"))
        css = row.styleSheet()
        self.assertNotIn(f"background:{theme.tok('trk-selected')}", css)    # без заливки — только рамка
        self.assertIn(f"background:{theme.tok('trk-free')}", css)
        self.assertIn(f"{theme.px(3)}px solid {theme.tok('accent')}", css)
        self.assertIn(f"QLabel#num{{background:{theme.tok('surface')}", css)   # номер не окрашивается

    def test_selected_busy_row_keeps_state_color(self):
        theme.apply_theme(_probe, "light", False)
        for color, state in ((PostColor.NOZZLE_UP, "gun"), (PostColor.FUELING, "fill"), (PostColor.DOSE_SET, "ready")):
            row = PostRow(1)
            row.selected = True
            row.set_view(PostView(pump=1, color=color, fuel="АИ-92"))
            css = row.styleSheet()
            self.assertIn(f"background:{theme.tok(theme.TRK_FILL[state])}", css)     # пистолет снят — жёлтый и т.д.
            self.assertIn(f"{theme.px(3)}px solid {theme.tok('accent')}", css)


class LayoutTests(unittest.TestCase):
    def setUp(self):
        theme.apply_theme(_probe, "light", False)
        self.w = make_ws()

    def tearDown(self):
        close_ws(self.w)
        self.w.journal.close()

    def test_fits_1280x720_without_scroll(self):
        self.assertLessEqual(self.w.minimumSizeHint().height(), 720)
        self.assertEqual(self.w.height(), 720)
        self.assertFalse(self.w.posts.scroll_visible())
        self.assertFalse(self.w.tank_strip.horizontalScrollBar().isVisible())

    def test_columns_fifty_fifty(self):
        left, right = self.w.trk_block.width(), self.w.panel.width()
        self.assertLessEqual(abs(left - right), 2)

    def test_frame_order_and_status_at_bottom(self):
        g = {n: getattr(self.w, n).geometry() for n in ("topbar", "tank_strip", "trk_block", "status")}
        self.assertLess(g["topbar"].top(), g["tank_strip"].top())
        self.assertLess(g["tank_strip"].bottom(), g["trk_block"].top())
        self.assertEqual(g["status"].bottom(), self.w.height() - 1)
        self.assertLessEqual(self.w.status.height(), theme.px(30))

    def test_rows_equal_height(self):
        heights = {r.height() for r in self.w.posts.rows.values()}
        self.assertLessEqual(max(heights) - min(heights), 1)

    def test_no_shop_row(self):
        self.assertNotIn(0, self.w.posts.rows)              # «Магазин» в списке ТРК не показывается

    def test_reorder_button_not_on_screen(self):
        self.assertFalse(self.w.panel.btn_reorder.isVisible())

    def test_exit_in_bottom_right_corner(self):
        b = self.w.btn_exit
        corner = b.mapTo(self.w, b.rect().bottomRight())
        self.assertGreater(corner.x(), self.w.width() - theme.px(40))
        self.assertGreater(corner.y(), self.w.status.geometry().top() - theme.px(40))

    def test_tank_cards_fixed_width(self):
        from azsfront.ui.tankstrip import CARD_WIDTH
        widths = {c.width() for c in self.w.tank_strip.chips}
        self.assertEqual(widths, {theme.px(CARD_WIDTH)})
        self.w.resize(1600, 720)
        app.processEvents()
        self.assertEqual({c.width() for c in self.w.tank_strip.chips}, {theme.px(CARD_WIDTH)})

    def test_only_one_selected(self):
        self.w.select(3)
        self.assertEqual([p for p, r in self.w.posts.rows.items() if r.selected], [3])

    def test_selecting_updates_panel_title(self):
        self.w.select(5)
        self.assertIn("ТРК 5", self.w.panel.header.text())
        self.assertIn("ТРК 5", self.w.panel.ops_box.title())

    def test_buttons_min_44(self):
        for b in (self.w.panel.btn_start, self.w.panel.btn_stop, self.w.panel.btn_stop_all, self.w.panel.btn_more):
            self.assertGreaterEqual(b.height(), 44)
            self.assertGreaterEqual(b.width(), 44)

    def test_button_hierarchy(self):
        p = self.w.panel
        p.update_for(1, PostView(pump=1, color=PostColor.DOSE_SET, fuel="АИ-92"))
        self.assertEqual(p.btn_start.property("kind"), "primary")
        p.update_for(1, PostView(pump=1, color=PostColor.FUELING, fuel="АИ-92"))
        self.assertEqual(p.btn_start.property("kind"), "")
        self.assertEqual(p.btn_stop.property("kind"), "danger")
        self.assertEqual(p.btn_stop_all.property("kind"), "danger")
        self.assertEqual(p.btn_order.property("kind"), "primary")

    def test_theme_switch_without_restart(self):
        row = self.w.posts.rows[1]
        self.w.set_look("dark", False)
        dark = theme.THEMES["dark"]
        css = self.w.posts.rows[2].styleSheet()
        self.assertTrue(any(dark[t] in css for t in theme.TRK_FILL.values()), css)   # заливка — тёмной темы
        self.assertIn(dark["badge-bg"], css)
        self.assertIs(self.w.posts.rows[1], row)                 # те же строки, не новая разметка
        self.assertIn(theme.THEMES["dark"]["bg"], self.w.styleSheet())
        self.w.set_look("light", False)


class TankTests(unittest.TestCase):
    def tv(self, level, remaining=Decimal(1000), **kw):
        return TankView(1, "АИ-92", remaining, Decimal(100), level, False, **kw)

    def test_fill_colour_by_share(self):
        self.assertEqual(fill_token(self.tv(0.8)), "tank-ok")
        self.assertEqual(fill_token(self.tv(0.3)), "tank-mid")
        self.assertEqual(fill_token(self.tv(0.04)), "tank-crit")
        self.assertEqual(fill_token(self.tv(0.0, Decimal(0))), "tank-crit")

    def test_no_data_and_captions(self):
        self.assertTrue(no_data(self.tv(0.5, offline=True)))
        labels = [r[0] for r in card_rows(self.tv(0.5, level_mm=Decimal(500), water_l=Decimal(10)))]
        self.assertEqual(labels, ["к приему, л", "% заполнения", "всего, л", "вода, л", "уровень, мм"])
        colours = [r[2] for r in card_rows(self.tv(0.5))]
        self.assertEqual(colours[3:], ["tank-water", "tank-level"])


class StatusTests(unittest.TestCase):
    def setUp(self):
        theme.apply_theme(_probe, "light", False)
        self.w = make_ws(default_config())

    def tearDown(self):
        close_ws(self.w)
        self.w.journal.close()

    def test_indicator_shows_state_word_and_colour(self):
        s = self.w.status
        for state, word, token in (("ok", "онлайн", "dot-ok"), ("warn", "внимание", "dot-warn"),
                                   ("bad", "нет связи", "dot-err")):
            s.set_indicator("kkt", "Касса", state)
            self.assertEqual(s.indicators["kkt"][1].text(), f"Касса: {word}")
            self.assertIn(theme.tok(token), s.indicator_dot("kkt").styleSheet())

    def test_only_known_devices(self):
        self.assertEqual(list(self.w.status.indicators), ["kkt"])


if __name__ == "__main__":
    unittest.main()


class FixedTrkRows(unittest.TestCase):
    def test_rows_fixed_height_shrink_only_when_needed(self):
        from azsfront.ui.posts import MIN_ROW_HEIGHT, ROW_HEIGHT, fit_row_height
        from azsfront.ui.theme import px
        self.assertEqual(fit_row_height(4, 2000, 8), px(ROW_HEIGHT))          # места много — высота постоянная
        self.assertEqual(fit_row_height(10, 400, 4), (400 - 9 * 4) // 10)     # не помещаются — поровну
        self.assertEqual(fit_row_height(20, 100, 4), px(MIN_ROW_HEIGHT))      # но не ниже минимума


class CashDialogFits(unittest.TestCase):
    def test_whole_text_visible(self):
        from datetime import datetime
        from azsfront.controller import Journal
        from azsfront.shift.service import ShiftService
        from azsfront.ui.cashdialog import CashDialog
        j = Journal(":memory:")
        self.addCleanup(j.close)
        svc = ShiftService(j, clock_now=lambda: datetime(2026, 10, 21, 20, 0, 0))
        svc.sj.open("Иванов", "", "2026-10-21T08:00:00")
        d = CashDialog(svc, {"payments": {"наличные": {"kind": "cash"}}}, j)
        d.show()
        d.to_bank.setText("abc")                                    # строка ошибки появилась — окно подросло
        self.assertGreaterEqual(d.height(), d.layout().totalSizeHint().height())
        d.close()


class PricesDialogFits(unittest.TestCase):
    def test_table_without_scroll(self):
        from types import SimpleNamespace as NS
        from azsfront.ui.pricesdialog import PricesDialog
        fuels = [{"name": f"Т{i}", "price": "50.00"} for i in range(8)]
        d = PricesDialog(NS(shift=NS(is_open=False), _pending=None, _saved=None, config={"fuels": fuels}))
        d.show()
        t = d.table
        self.assertEqual(t.verticalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
        self.assertGreaterEqual(t.viewport().height(), sum(t.rowHeight(r) for r in range(t.rowCount())))
        self.assertGreaterEqual(d.height(), d.layout().totalSizeHint().height())
        d.close()
