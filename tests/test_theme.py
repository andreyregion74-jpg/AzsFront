"""Темы (светлая голубая / тёмная) и крупный шрифт: токены, контраст, переключение на лету, настройки."""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtWidgets import QWidget  # noqa: E402

from ws_helpers import close_ws  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.postmodel import PostColor  # noqa: E402
from azsfront.ui.prefs import DEFAULTS, load_prefs, save_prefs  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()


_probe = QWidget()                      # тема применяется к лёгкому виджету, не ко всему приложению (оно в тестах тяжёлое)


def reset():
    theme.apply_theme(_probe, "light", False)


class TokenTests(unittest.TestCase):
    def test_same_tokens_in_both_themes(self):
        self.assertEqual(set(theme.THEMES["light"]), set(theme.THEMES["dark"]))
        for name in ("bg", "surface", "bar", "bar_text", "text", "text_muted", "border", "btn_bg", "btn_text",
                     "btn_border", "btn_dis_bg", "btn_dis_text", "btn_sel_bg", "btn_sel_text", "field_bg",
                     "post", "red_msg", "yellow_msg", "shop", "num_fueling", "ok_green"):
            for t in theme.THEMES.values():
                self.assertIn(name, t)
        for t in theme.THEMES.values():
            self.assertEqual(set(t["post"]), set(PostColor))

    def test_contrast_of_main_pairs(self):
        pairs = [("text", "bg"), ("text", "surface"), ("bar_text", "bar"), ("btn_text", "btn_bg"),
                 ("btn_dis_text", "btn_dis_bg"), ("btn_sel_text", "btn_sel_bg"), ("field_text", "field_bg"),
                 ("text_muted", "bg"), ("text_muted", "surface"), ("ok_green", "field_bg"), ("ink", "field_bg"),
                 ("text", "tab_sel"), ("red_text", "bg"), ("ok_green", "bg"), ("red_text", "surface")]
        for name, t in theme.THEMES.items():
            for fg, bg in pairs:
                self.assertGreaterEqual(theme.contrast(t[fg], t[bg]), 4.5, f"{name}: {fg} на {bg}")
            for color, (bg, fg) in t["post"].items():      # заливка строки поверх карточки (surface)
                # заблокирована / отключена — нарочно приглушённый текст макета (как недоступная кнопка)
                need = 3.0 if color in (PostColor.BLOCKED, PostColor.DISABLED) else 4.5
                self.assertGreaterEqual(theme.contrast(fg, theme.solid(bg, t["surface"])), need,
                                        f"{name}: пост {color}")
            for key in ("shop", "red_msg", "yellow_msg", "num_fueling"):
                bg, fg = t[key]
                self.assertGreaterEqual(theme.contrast(fg, bg), 4.5, f"{name}: {key}")

    def test_post_colors_distinguishable(self):
        from azsfront.ui.postmodel import PostColor
        # 9 состояний спецификации: «Готов к пуску», «Авария», «Заблокирована/Отключена» — одной заливкой
        same = {PostColor.DOSE_UP, PostColor.WRONG_FUEL, PostColor.DISABLED}
        for name, t in theme.THEMES.items():
            bgs = [bg for c, (bg, _) in t["post"].items() if c not in same]
            self.assertEqual(len(set(bgs)), len(bgs), name)

    def test_contrast_formula(self):
        self.assertAlmostEqual(theme.contrast("#000000", "#ffffff"), 21.0, places=1)
        self.assertAlmostEqual(theme.contrast("#ffffff", "#ffffff"), 1.0, places=2)

    def test_no_raw_hex_outside_theme(self):
        base = Path(__file__).resolve().parents[1]
        bad = []
        for f in [*(base / "azsfront" / "ui").rglob("*.py"), *(base / "tools").rglob("*.py")]:
            if f.name in ("theme.py", "make_icon.py"):     # make_icon — цвета самого значка, от темы не зависят
                continue
            for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", line) and not line.lstrip().startswith("#"):
                    bad.append(f"{f.name}:{i}")
        self.assertEqual(bad, [])


class FontTests(unittest.TestCase):
    def tearDown(self):
        reset()

    def test_default_is_light_and_normal(self):
        reset()
        self.assertEqual((theme.theme_name(), theme.is_large()), ("light", False))
        self.assertEqual(theme.base_font().pixelSize(), 14)

    def test_large_font_adds_30_percent(self):
        reset()
        normal, mono = theme.base_font().pixelSize(), theme.mono_font(13).pointSize()
        theme.apply_theme(_probe, "light", True)
        self.assertAlmostEqual(theme.base_font().pixelSize() / normal, 1.3, delta=0.05)
        self.assertAlmostEqual(theme.mono_font(13).pointSize() / mono, 1.3, delta=0.1)
        self.assertAlmostEqual(theme.px(40), 52, delta=1)

    def test_unknown_theme_rejected(self):
        with self.assertRaises(ValueError):
            theme.apply_theme(_probe, "розовая", False)


def make_ws(size=(1280, 1024)):
    cfg = default_config()
    j = Journal(":memory:")
    st = Station(cfg, j)
    w = Workstation(st, cfg, j)
    w.prefs_path = None                  # тесты не пишут в data/
    w.resize(*size)
    w.show()
    app.processEvents()
    return st, w, j


class WorkstationLookTests(unittest.TestCase):
    def setUp(self):
        reset()
        self.st, self.w, self.j = make_ws()

    def tearDown(self):
        reset()
        close_ws(self.w)
        self.j.close()

    def test_switch_theme_changes_open_workstation(self):
        light_qss = self.w.styleSheet()
        row = next(iter(self.w.posts.rows.values()))
        before = row.styleSheet()
        self.assertIn(theme.THEMES["light"]["bg"], light_qss)
        self.w.set_look("dark", False)
        app.processEvents()
        self.assertNotEqual(self.w.styleSheet(), light_qss)
        self.assertIn(theme.THEMES["dark"]["bg"], self.w.styleSheet())
        self.assertNotIn(theme.THEMES["light"]["bg"], self.w.styleSheet())
        self.assertNotEqual(row.styleSheet(), before)
        self.w.set_look("light", False)
        self.assertEqual(self.w.styleSheet(), light_qss)

    def test_switch_theme_changes_app_palette(self):
        """Фон страниц без своего QSS («Смена», меню, окна поверх) берётся из палитры — она тоже меняется."""
        from PySide6.QtGui import QPalette
        self.w.set_look("dark", False)
        pal = app.palette()
        self.assertEqual(pal.color(QPalette.Window).name(), theme.THEMES["dark"]["bg"])
        self.assertEqual(pal.color(QPalette.WindowText).name(), theme.THEMES["dark"]["text"])
        self.assertEqual(pal.color(QPalette.Button).name(), theme.THEMES["dark"]["btn_bg"])
        self.w.set_look("light", False)
        self.assertEqual(app.palette().color(QPalette.Window).name(), theme.THEMES["light"]["bg"])

    def test_switch_large_font_enlarges_widgets(self):
        row = next(r for p, r in self.w.posts.rows.items() if p)
        h, f = row.minimumHeight(), row.fuel.font().pixelSize()
        title = self.w.title.font().pixelSize()
        self.w.set_look("light", True)
        app.processEvents()
        self.assertGreater(row.fuel.font().pixelSize(), f)
        self.assertGreater(self.w.title.font().pixelSize(), title)
        self.assertGreater(row.minimumHeight(), h)      # строки тянутся на колонку; растёт их минимум
        self.w.set_look("light", False)
        app.processEvents()
        self.assertEqual(row.fuel.font().pixelSize(), f)
        self.assertEqual(row.minimumHeight(), h)

    def test_large_font_keeps_two_basket_rows(self):
        self.w.set_look("light", True)
        app.processEvents()
        t = self.w.basket.table
        self.assertGreaterEqual(t.viewport().height() // t.rowHeight(0), 2)

    def test_large_font_ten_posts_and_two_basket_rows_fit_1280x1024(self):
        from test_workstation_layout import pumps_config
        cfg = pumps_config(10)
        j = Journal(":memory:")
        st = Station(cfg, j)
        w = Workstation(st, cfg, j)
        w.prefs_path = None
        try:
            w.set_look("light", True)
            w.resize(1280, 1024)
            w.show()
            app.processEvents()
            t = w.basket.table
            self.assertGreaterEqual(t.viewport().height() // t.rowHeight(0), 2)
            self.assertEqual(len(w.posts.rows), 10)             # строки «Магазин» в списке ТРК нет
            self.assertFalse(w.posts.scroll_visible())          # все 10 постов без прокрутки
            self.assertLessEqual(w.panel.geometry().bottom(), w.height())
        finally:
            theme.apply_theme(w, "light", False)
            close_ws(w)
            j.close()

    def test_buttons_are_bold_and_scale(self):
        b = self.w.panel.btn_stop
        self.assertTrue(b.font().bold())
        px0 = b.font().pixelSize()
        self.w.set_look("light", True)
        self.assertGreater(b.font().pixelSize(), px0)
        self.assertTrue(self.w.btn_exit.font().bold())

    def test_app_font_scales_groupbox_messagebox_and_confirmations(self):
        from unittest import mock
        from PySide6.QtWidgets import QGroupBox, QMessageBox
        from azsfront.ui import emergencydialog, orderdialog
        from azsfront.ui import workstation as wsmod
        self.w.set_look("light", True)
        app.processEvents()
        want = theme.base_font().pixelSize()
        self.assertGreaterEqual(want, 18)
        for g in self.w.panel.findChildren(QGroupBox):       # подписи секций по макету мельче (13 px), растут так же
            self.assertEqual(g.font().pixelSize(), theme.px(13), g.title())
        self.assertEqual(QMessageBox(QMessageBox.Question, "t", "x", QMessageBox.Yes, self.w).font().pixelSize(), want)
        seen = []

        def fake_exec(box):
            seen.append(box.font().pixelSize())
            return QMessageBox.Yes
        nz = self.st.nozzles[0]
        with mock.patch.object(QMessageBox, "exec", fake_exec):
            orderdialog.ask_liters(self.w, "200")
            wsmod.ask_cancel(self.w, nz)
            wsmod.ask_unverified(self.w, nz)
            emergencydialog.ask_over(self.w, "x")
        self.assertEqual(seen, [want] * 4)

    def test_table_header_font_scales(self):
        self.w.set_look("light", True)
        self.assertEqual(self.w.basket.table.horizontalHeader().font().pixelSize(), theme.px(13))

    def test_large_font_liters_and_amount_do_not_touch(self):
        from azsfront.ui.postmodel import PostView
        self.w.set_look("light", True)
        row = next(r for p, r in self.w.posts.rows.items() if p)
        row.set_view(PostView(pump=1, color=PostColor.FUELING, fuel="АИ-92", order="500 ₽", liters="12,34",
                              amount="759,23", fuel_bold=True))
        app.processEvents()
        # макет: литры над суммой, в одну колонку, по правому краю; не перекрываются
        self.assertLessEqual(row.liters.geometry().bottom(), row.amount.geometry().top())
        self.assertGreaterEqual(row.liters.width(), row.liters.fontMetrics().horizontalAdvance("00000,00 л"))

    def test_large_font_tank_strip_has_no_scroll(self):
        self.w.set_look("light", True)
        self.w.refresh_tanks(self.w.clock())
        app.processEvents()
        strip = self.w.tank_strip
        self.assertTrue(strip.chips)
        self.assertEqual(strip.horizontalScrollBar().maximum(), 0)
        self.assertTrue(all(c.toolTip() for c in strip.chips))
        self.assertNotIn("к приёму", strip.chips[0].text())

    def test_mainmenu_root_gets_theme_and_font(self):
        from azsfront.ui.mainmenu import MainMenu
        m = MainMenu(self.st, default_config(), self.j, Path(tempfile.mkdtemp()) / "c.json")
        try:
            self.assertIn(theme.THEMES["light"]["bg"], m.styleSheet())
            theme.apply_theme(self.w, "dark", True)
            m.relook()
            self.assertIn(theme.THEMES["dark"]["bg"], m.styleSheet())
            self.assertEqual(m.font().pixelSize(), theme.base_font().pixelSize())
        finally:
            m.gauges.stop()
            m.deleteLater()

    def test_set_look_saves_prefs(self):
        with tempfile.TemporaryDirectory() as d:
            self.w.prefs_path = Path(d) / "ui_prefs.json"
            self.w.set_look("dark", True)
            self.assertEqual(load_prefs(self.w.prefs_path), {"theme": "dark", "large": True})

    def test_number_plate_same_in_all_states(self):
        # макет: плашка номера одна для всех состояний (налив — заливкой строки и бейджем)
        row = next(r for p, r in self.w.posts.rows.items() if p)
        before = row.styleSheet()
        row.set_fueling_number(True)
        self.assertEqual(row.styleSheet(), before)


class PrefsTests(unittest.TestCase):
    def test_defaults_when_missing_or_broken(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ui_prefs.json"
            self.assertEqual(load_prefs(p), DEFAULTS)
            p.write_text("{битый json", encoding="utf-8")
            self.assertEqual(load_prefs(p), DEFAULTS)
            p.write_text('["список"]', encoding="utf-8")
            self.assertEqual(load_prefs(p), DEFAULTS)
            p.write_text('{"theme": "розовая", "large": "да"}', encoding="utf-8")
            self.assertEqual(load_prefs(p), DEFAULTS)

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "ui_prefs.json"
            self.assertTrue(save_prefs({"theme": "dark", "large": True}, p))
            self.assertEqual(load_prefs(p), {"theme": "dark", "large": True})

    def test_save_failure_is_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "file"
            blocker.write_text("x")
            self.assertFalse(save_prefs({"theme": "dark"}, blocker / "ui_prefs.json"))


if __name__ == "__main__":
    unittest.main()
