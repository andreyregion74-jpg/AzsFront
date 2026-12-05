"""Тема главного экрана: токены цвета (голубая светлая — по умолчанию, и тёмная), крупный шрифт, QSS.

Цвета берутся только отсюда: `tok(имя)` отдаёт значение текущей темы. Переключение на лету — `apply_theme`.
Размеры в пикселях, зависящие от шрифта, пропускаются через `px()` — при «крупном шрифте» они растут на ~30 %."""

from __future__ import annotations

from .postmodel import PostColor

FONT = "Segoe UI"
MONO = "Consolas"
MIN_BUTTON = 40
LARGE_SCALE = 1.3                  # «крупный шрифт для слабовидящих» — все размеры +30 %
BASE_PX = 14
DEFAULT_THEME = "light"

# ---------- токены (спецификация «АРМ оператора АЗС», макеты v7 — светлая и dark_v2 — тёмная) ----------
# Имена с дефисом — из спецификации (раздел 1) и макетов; две темы — один набор имён. Старые ключи
# с подчёркиванием (ими пользуются окна настроек, отчётов, диалоги) выводятся из тех же значений ниже.

SPEC: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#f5f7fa", "surface": "#ffffff", "surface-alt": "#edf1f6", "border": "#d8dfe7",
        "text": "#1a2733", "text-muted": "#5a6b7b", "accent": "#1e6de5",
        "trk-free": "rgba(255,255,255,1)", "trk-ready": "rgba(224,145,18,.40)", "trk-fill": "rgba(14,159,110,.34)",
        "trk-gun": "rgba(245,197,24,.60)", "trk-underfill": "rgba(31,107,69,.38)", "trk-alarm": "rgba(229,72,77,.34)",
        "trk-nosignal": "rgba(23,25,28,.82)", "trk-locked": "rgba(185,194,204,.30)",
        "trk-selected": "#0e9f6e", "trk-selected-text": "#ffffff",           # выбранная ТРК: сплошная, белый текст
        "trk-nosignal-text": "#ffffff", "trk-locked-text": "#6b7684",        # макет v7: .st-nolink, .st-locked
        "trk-row-border": "#e4e9ef",                                         # макет v7: --line (рамка «Свободен»)
        "badge-bg": "rgba(255,255,255,.85)", "badge-border": "rgba(0,0,0,.10)",
        "badge-sel-bg": "rgba(255,255,255,.14)",                          # тёмный макет: бейдж выбранной ТРК
        "num-nosignal-bg": "rgba(255,255,255,.12)", "num-nosignal-br": "rgba(255,255,255,.3)",   # v7 .st-nolink .num
        "tank-ok": "#b9d9cb", "tank-mid": "#e4d9a8", "tank-crit": "#e3b8bc", "tank-track": "#edf1f6",
        "tank-nodata": "#c7d0da",
        "tank-card": "#f5f7fa", "tanks-panel": "#ffffff",                    # макет v7: .tank — bg, .tanks — card
        "tank-water": "#2c6fb5", "tank-level": "#a8741a",                    # макет v7: .trow .w / .lv
        "tank-water-fill": "rgba(44,111,181,.45)",                           # слой воды (тёмный макет), цвет «вода» v7
        "tank-crit-br": "#e5484d", "tank-crit-bg": "rgba(229,72,77,.06)",     # макет v7: .tank.crit
        "btn-primary": "rgba(30,109,229,.14)", "btn-primary-br": "#1e6de5", "btn-primary-text": "#1e6de5",
        "btn-danger-br": "#e5484d", "btn-danger-bg": "rgba(229,72,77,.10)", "btn-danger-text": "#c43a3f",
        "btn-neutral": "#edf1f6", "btn-hover": "rgba(30,109,229,.22)",
        "ptitle-bg": "#eaf1fd", "ptitle-text": "#1e6de5",                    # макет v7: .ptitle
        "ops-bg": "#ffffff", "ops-border": "#d8dfe7",                        # правая колонка — одна карточка (v7)
        "ops-sec-bg": "rgba(0,0,0,0)", "ops-sec-border": "rgba(0,0,0,0)",    # секции без своих рамок (v7)
        "logo": "#1e6de5",
        "dot-ok": "#0e9f6e", "dot-warn": "#e8a03c", "dot-err": "#e5484d", "dot-off": "#c7d0da",
    },
    "dark": {
        "bg": "#12161b", "surface": "#1a2027", "surface-alt": "#202830", "border": "#2c3540",
        "text": "#e7ecf2", "text-muted": "#93a3b4", "accent": "#4d8df0",
        "trk-free": "rgba(255,255,255,.04)", "trk-ready": "rgba(224,145,18,.42)", "trk-fill": "rgba(30,160,105,.42)",
        "trk-gun": "rgba(245,197,24,.40)", "trk-underfill": "rgba(46,125,80,.48)", "trk-alarm": "rgba(200,60,64,.48)",
        "trk-nosignal": "rgba(10,11,13,.90)", "trk-locked": "rgba(120,132,145,.18)",
        "trk-selected": "#1f7a52", "trk-selected-text": "#ffffff",
        "trk-nosignal-text": "#ffffff", "trk-locked-text": "#8b98a5",
        "trk-row-border": "#2c3540",
        "badge-bg": "#202830", "badge-border": "#2c3540",
        "badge-sel-bg": "rgba(255,255,255,.14)",
        "num-nosignal-bg": "rgba(255,255,255,.12)", "num-nosignal-br": "rgba(255,255,255,.3)",
        "tank-ok": "#7fb99a", "tank-mid": "#c2b27e", "tank-crit": "#c98a90", "tank-track": "#202830",
        "tank-nodata": "#3a4550",
        "tank-card": "#202830", "tanks-panel": "#12161b",                    # тёмный макет: .tank — panel2
        "tank-water": "#5a8fd9", "tank-level": "#d9a85c",
        "tank-water-fill": "rgba(90,143,217,.55)",
        "tank-crit-br": "#c05055", "tank-crit-bg": "rgba(200,60,64,.14)",
        "btn-primary": "rgba(77,141,240,.20)", "btn-primary-br": "rgba(90,143,217,.40)", "btn-primary-text": "#a8c6ea",
        "btn-danger-br": "#c05055", "btn-danger-bg": "rgba(200,60,64,.14)", "btn-danger-text": "#e59093",
        "btn-neutral": "#202830", "btn-hover": "#2a3440",
        "ptitle-bg": "#202830", "ptitle-text": "#e7ecf2",                    # тёмный макет: .bigtitle
        "ops-bg": "rgba(0,0,0,0)", "ops-border": "rgba(0,0,0,0)",            # тёмный макет: блоки — свои карточки
        "ops-sec-bg": "#1a2027", "ops-sec-border": "#2c3540",
        "logo": "#e7ecf2",
        "dot-ok": "#5fa985", "dot-warn": "#e8b04a", "dot-err": "#e57b7f", "dot-off": "#4a5560",
    },
}

# бейдж состояния ТРК: (цвет текста, рамка); светлый макет — текст основным цветом, тёмный — свой у состояния
_BADGE_LIGHT = {s: ("#1a2733", "rgba(0,0,0,.10)") for s in
                ("free", "ready", "fill", "gun", "underfill", "alarm", "nosignal", "locked", "disabled")}
_BADGE_DARK = {"free": ("#93a3b4", "#2c3540"), "ready": ("#e8b04a", "rgba(232,176,74,.33)"),
               "fill": ("#6fd3a8", "rgba(111,211,168,.33)"), "gun": ("#e8c555", "rgba(232,197,85,.33)"),
               "underfill": ("#5fa985", "rgba(95,169,133,.33)"), "alarm": ("#e57b7f", "rgba(229,123,127,.33)"),
               "nosignal": ("#c97b7e", "rgba(201,123,126,.33)"), "locked": ("#8b98a5", "rgba(139,152,165,.33)"),
               "disabled": ("#8b98a5", "rgba(139,152,165,.33)")}

# состояние ТРК (9 из спецификации) -> токен заливки строки
TRK_FILL = {"free": "trk-free", "ready": "trk-ready", "fill": "trk-fill", "gun": "trk-gun",
            "underfill": "trk-underfill", "alarm": "trk-alarm", "nosignal": "trk-nosignal",
            "locked": "trk-locked", "disabled": "trk-locked"}


def trk_text(t: dict, state: str) -> str:
    """Цвет текста строки ТРК по состоянию: «Нет связи» — белый, заблокирована/отключена — приглушённый."""
    if state == "nosignal":
        return t["trk-nosignal-text"]
    if state in ("locked", "disabled"):
        return t["trk-locked-text"]
    return t["text"]


def _post_table(t: dict) -> dict:
    """Старая легенда (PostColor -> фон, текст) через 9 состояний спецификации: ею красятся полоса постов поверх
    второго окна и плашки резервуаров «нет связи» / «заблокирован»."""
    from .postmodel import TRK_STATE_OF
    return {color: (t[TRK_FILL[state]], trk_text(t, state)) for color, state in TRK_STATE_OF.items()}


def _legacy(t: dict, dark: bool) -> dict:
    """Ключи остальных окон — из значений спецификации (одна палитра на всю программу)."""
    return {
        "text_muted": t["text-muted"], "bar": t["surface-alt"], "bar_text": t["text"],
        "border_soft": t["border"],
        "btn_bg": t["btn-neutral"], "btn_text": t["text"], "btn_border": t["border"], "btn_hover": t["btn-hover"],
        "btn_dis_bg": "#20262d" if dark else "#f3f5f8",
        "btn_dis_text": "#8a97a5" if dark else "#5f6e7b",
        "btn_dis_border": t["border"],
        "btn_sel_bg": "#3c6896" if dark else "#1a5bc4", "btn_sel_text": "#ffffff",
        "field_bg": "#14181c" if dark else "#ffffff", "field_text": t["text"],
        "ink": t["text"],
        "ok_green": "#7cc994" if dark else "#1a7f37",
        "red_text": "#ef9289" if dark else "#b3261e",
        "warn_text": "#e0c060" if dark else "#8a6d00",
        "grid": t["border"], "row_border": t["trk-row-border"], "row_selected": t["accent"],
        "row_marked": t["btn-danger-br"],
        "tab_sel": "#3d5a78" if dark else "#c9dcf7",
        "shop": (t["surface-alt"], t["text"]),
        "red_msg": ("#8a3a33", "#fbe9e7") if dark else ("#d03a30", "#ffffff"),
        "yellow_msg": ("#76662a", "#fbf5dd") if dark else ("#f1e7b5", "#5a4a14"),
        "grey_msg": ("#5a6168", "#eef1f3") if dark else ("#c9ced3", "#27313b"),
        "green_msg": ("#2f6b3f", "#e8f5ec") if dark else ("#cdebd5", "#0f3d1c"),
        "num_fueling": (t["surface"], t["text"]),
        "ind_ok": t["dot-ok"], "ind_warn": t["dot-warn"], "ind_bad": t["dot-err"], "ind_off": t["dot-off"],
        "badge": _BADGE_DARK if dark else _BADGE_LIGHT,
    }


THEMES: dict[str, dict] = {}
for _name, _spec in SPEC.items():
    _t = dict(_spec)
    _t.update(_legacy(_spec, _name == "dark"))
    _t["post"] = _post_table(_t)
    THEMES[_name] = _t

THEMES["bold"] = dict(THEMES["light"])      # «светлая, жирный текст»: палитра светлой, всё начертание — жирное
BOLD_THEMES = {"bold"}
THEME_TITLES = {"light": "светлая", "dark": "тёмная", "bold": "жирный текст"}

POST_COLORS = THEMES["light"]["post"]   # для кода и тестов, которым нужна светлая легенда; живое значение — tok("post")

_state = {"name": DEFAULT_THEME, "large": False}


# ---------- текущее состояние ----------

def theme_name() -> str:
    return _state["name"]


def is_large() -> bool:
    return _state["large"]


def is_bold() -> bool:
    """Тема с жирным текстом (для плохо читаемых мониторов)."""
    return _state["name"] in BOLD_THEMES


def tok(name: str):
    """Токен текущей темы."""
    return THEMES[_state["name"]][name]


def scale() -> float:
    return LARGE_SCALE if _state["large"] else 1.0


def px(n: int | float) -> int:
    """Размер в пикселях с учётом «крупного шрифта»."""
    return int(round(n * scale()))


def min_button() -> int:
    return px(MIN_BUTTON)


# ---------- шрифты ----------

def mono_font(points: int):
    """Моноширинный шрифт для цифр налива; запасной вариант — любой моноширинный. Размер масштабируется."""
    from PySide6.QtGui import QFont
    f = QFont(MONO, px(points))
    f.setStyleHint(QFont.Monospace)
    f.setFixedPitch(True)
    return f


def base_font():
    from PySide6.QtGui import QFont
    f = QFont(FONT)
    f.setPixelSize(px(BASE_PX))
    f.setBold(is_bold())
    return f


def button_font(size: int = BASE_PX):
    """Шрифт кнопок — полужирный (задаётся шрифтом, не QSS)."""
    return px_font(size, bold=True)


def bold_buttons(root, skip=()) -> None:
    """Всем кнопкам под `root` — полужирный шрифт текущего размера (кроме перечисленных предков `skip`)."""
    from PySide6.QtWidgets import QPushButton
    for b in root.findChildren(QPushButton):
        if not any(s.isAncestorOf(b) for s in skip):
            b.setFont(button_font())


def num_font(size: int = BASE_PX, bold: bool = False):
    """Шрифт цифр (литры, суммы, цены): тот же основной, с табличными цифрами (tnum) — колонки не прыгают."""
    from PySide6.QtGui import QFont
    f = px_font(size, bold)
    try:
        f.setFeature(QFont.Tag("tnum"), 1)
    except (AttributeError, TypeError):          # старый Qt: у Segoe UI цифры и так одинаковой ширины
        pass
    return f


def px_font(size: int, bold: bool = False):
    """Основной шрифт заданного (немасштабированного) размера в пикселях."""
    f = base_font()
    f.setPixelSize(px(size))
    f.setBold(bold or is_bold())
    return f


# ---------- контраст (WCAG) ----------

def _lin(c: int) -> float:
    v = c / 255
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def rgba(color: str) -> tuple[int, int, int, float]:
    """«#rrggbb» или «rgba(r,g,b,a)» -> (r, g, b, a)."""
    c = color.strip()
    if c.startswith("rgba("):
        r, g, b, a = (x.strip() for x in c[5:-1].split(","))
        return int(r), int(g), int(b), float(a)
    h = c.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0


def solid(color: str, over: str) -> str:
    """Цвет с прозрачностью поверх фона `over` -> непрозрачный «#rrggbb» (для расчёта контраста)."""
    r, g, b, a = rgba(color)
    br, bg_, bb, _ = rgba(over)
    mix = (round(r * a + br * (1 - a)), round(g * a + bg_ * (1 - a)), round(b * a + bb * (1 - a)))
    return "#" + "".join(f"{v:02x}" for v in mix)


def qcolor(color: str):
    """Токен -> QColor (с прозрачностью)."""
    from PySide6.QtGui import QColor
    r, g, b, a = rgba(color)
    return QColor(r, g, b, round(a * 255))


def luminance(hex_color: str) -> float:
    if hex_color.startswith("rgba("):
        hex_color = solid(hex_color, "#ffffff")
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# ---------- QSS ----------

CHECK_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M3 8.5l3.2 3.2L13 4.8" '
             'fill="none" stroke="{color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>')


def check_icon(color: str = "#ffffff") -> str:
    """Файл галочки для QSS (`image: url(...)`): Qt берёт картинку индикатора только из файла — пишем во временную
    папку один раз на цвет (у собранного exe данных пакета на диске может не быть)."""
    import tempfile
    from pathlib import Path
    path = Path(tempfile.gettempdir()) / f"azsfront-check-{color.lstrip('#')}.svg"
    try:
        if not path.exists():
            path.write_text(CHECK_SVG.format(color=color), encoding="utf-8")
    except OSError:
        return ""
    return path.as_posix()


def _indicator_qss(t: dict) -> str:
    """Флажки (QCheckBox, флажки в таблицах и дереве): заметная рамка, выбранный — синий квадрат с белой галочкой."""
    size, icon = px(16), check_icon("#ffffff")
    image = f"image: url({icon});" if icon else ""
    sel = "QCheckBox::indicator, QGroupBox::indicator, QAbstractItemView::indicator"
    return f"""
{sel} {{ width: {size}px; height: {size}px; border: 2px solid {t['ink']}; border-radius: 3px;
    background: {t['field_bg']}; }}
{sel.replace("::indicator", "::indicator:checked")} {{ background: {t['btn_sel_bg']}; border-color: {t['btn_sel_bg']}; {image} }}
{sel.replace("::indicator", "::indicator:disabled")} {{ background: {t['btn_dis_bg']}; border-color: {t['btn_dis_border']}; }}
{sel.replace("::indicator", "::indicator:checked:disabled")} {{ background: {t['btn_dis_text']};
    border-color: {t['btn_dis_text']}; {image} }}
"""


def build_qss(name: str | None = None) -> str:
    t = THEMES[name or _state["name"]]
    mb = min_button()
    return f"""
* {{ color: {t['text']}; {'font-weight: bold;' if (name or _state['name']) in BOLD_THEMES else ''} }}
QWidget#workstation, QWidget#mainmenu, QWidget#overlay {{ background: {t['bg']}; }}
QDialog, QMessageBox {{ background: {t['bg']}; }}
QLabel#title {{ padding: 2px 8px; color: {t['bar_text']}; background: {t['bar']}; border-radius: 4px; }}
QLabel#header {{ padding: 4px 8px; color: {t['bar_text']}; background: {t['bar']}; border-radius: 4px; }}
QLabel#basketHead {{ padding: 2px 8px; color: {t['bar_text']}; background: {t['bar']}; border-radius: 3px; }}
QLabel {{ background: transparent; }}
QPushButton {{ min-height: {mb}px; padding: 4px 12px; background: {t['btn_bg']}; color: {t['btn_text']};
              border: 2px solid {t['btn_border']}; border-radius: 4px; }}
QPushButton:hover {{ background: {t['btn_hover']}; }}
QPushButton:checked {{ background: {t['btn_sel_bg']}; color: {t['btn_sel_text']}; border-color: {t['ink']}; }}
QPushButton:disabled {{ background: {t['btn_dis_bg']}; color: {t['btn_dis_text']}; border-color: {t['btn_dis_border']}; }}
QFrame#panel {{ background: {t['surface']}; border: 1px solid {t['border_soft']}; border-radius: 4px; }}
QGroupBox {{ border: 1px solid {t['border']}; border-radius: 4px; margin-top: {px(14)}px; padding: {px(14)}px 6px 6px 6px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 0px; padding: 1px 10px;
                   background: {t['bar']}; color: {t['bar_text']}; border-radius: 3px; }}
QTableWidget {{ background: {t['surface']}; border: none; outline: none; }}
QTableWidget::item {{ border: none; }}
QHeaderView {{ background: {t['bar']}; }}
QHeaderView::section {{ background: {t['bar']}; color: {t['bar_text']}; border: none; padding: 2px 6px; }}
QLabel#chip {{ color: {t['text_muted']}; padding: 0 8px; }}
QLabel#hint {{ color: {t['text_muted']}; }}
QMenu {{ background: {t['surface']}; border: 1px solid {t['border']}; }}
QMenu::item:selected {{ background: {t['btn_hover']}; }}
QLineEdit, QPlainTextEdit, QTextBrowser, QDateTimeEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {t['field_bg']}; color: {t['field_text']}; border: 1px solid {t['border']}; border-radius: 3px; }}
QComboBox QAbstractItemView {{ background: {t['field_bg']}; color: {t['field_text']};
    selection-background-color: {t['tab_sel']}; selection-color: {t['field_text']}; }}
QTreeWidget, QListWidget {{ background: {t['surface']}; border: 1px solid {t['border_soft']}; }}
QTreeWidget::item:selected, QListWidget::item:selected {{ background: {t['tab_sel']}; color: {t['field_text']}; }}
QCheckBox, QRadioButton {{ background: transparent; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:horizontal {{ background: {t['bg']}; height: {px(14)}px; margin: 0; }}
QScrollBar:vertical {{ background: {t['bg']}; width: {px(14)}px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {t['border']}; border-radius: 6px; min-width: 30px; }}
QScrollBar::handle:vertical {{ background: {t['border']}; border-radius: 6px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: {t['bg']}; }}
QToolTip {{ background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']}; }}
""" + _indicator_qss(t) + _main_qss(t)


def _main_qss(t: dict) -> str:
    """Главное окно по макетам: шапка, карточки, правая панель, иерархия кнопок, статусбар."""
    mb, r = px(44), px(8)
    return f"""
QFrame#topbar, QFrame#statusbar {{ background: {t['surface']}; border: none; }}
QFrame#topbar {{ border-bottom: 1px solid {t['border']}; }}
QFrame#statusbar {{ border-top: 1px solid {t['border']}; }}
QLabel#logo {{ color: {t['logo']}; }}
QLabel#date, QLabel#shift {{ color: {t['text-muted']}; }}
QFrame#tanksPanel {{ background: {t['tanks-panel']}; border: none; border-bottom: 1px solid {t['border']}; }}
QFrame#trkBlock, QFrame#cart {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: {px(10)}px; }}
QFrame#ops {{ background: {t['ops-bg']}; border: 1px solid {t['ops-border']}; border-radius: {px(10)}px; }}
QFrame#opsSec {{ background: {t['ops-sec-bg']}; border: 1px solid {t['ops-sec-border']}; border-radius: {r}px; }}
QLabel#sec, QLabel#cartTitle {{ color: {t['text-muted']}; font-weight: 600; }}
QLabel#ptitle {{ background: {t['ptitle-bg']}; color: {t['ptitle-text']}; border-radius: {r}px;
                 padding: {px(7)}px {px(12)}px; }}
QFrame#ops QPushButton, QFrame#opsSec QPushButton {{ min-height: {mb - 10}px; padding: 4px 8px; background: {t['btn-neutral']};
    color: {t['text']}; border: 1px solid {t['border']}; border-radius: {r}px; }}
QFrame#ops QPushButton:hover, QFrame#opsSec QPushButton:hover {{ background: {t['btn-hover']}; }}
QFrame#ops QPushButton[kind="primary"], QFrame#opsSec QPushButton[kind="primary"] {{ background: {t['btn-primary']};
    border-color: {t['btn-primary-br']}; color: {t['btn-primary-text']}; }}
QFrame#ops QPushButton[kind="danger"], QFrame#opsSec QPushButton[kind="danger"] {{ background: {t['btn-danger-bg']};
    border-color: {t['btn-danger-br']}; color: {t['btn-danger-text']}; }}
QFrame#ops QPushButton:disabled, QFrame#opsSec QPushButton:disabled {{ background: {t['btn_dis_bg']};
    color: {t['btn_dis_text']}; border-color: {t['border']}; }}
QFrame#ops QPushButton:checked, QFrame#opsSec QPushButton:checked {{ background: {t['btn_sel_bg']};
    color: {t['btn_sel_text']}; }}
QFrame#ops QGroupBox {{ background: {t['ops-sec-bg']}; border: 1px solid {t['ops-sec-border']}; border-radius: {r}px;
    margin-top: 0px; padding: {px(20)}px {px(6)}px {px(6)}px {px(6)}px; }}
QFrame#ops QGroupBox::title {{ subcontrol-origin: padding; subcontrol-position: top left; left: {px(8)}px;
    top: {px(2)}px; padding: 0; background: transparent; color: {t['text-muted']}; }}
QLabel#lastSale {{ background: {t['bg']}; border: 1px solid {t['border']}; border-radius: {r}px;
    padding: {px(6)}px {px(10)}px; }}
QFrame#cart QTableWidget {{ background: {t['surface']}; }}
QFrame#cart QHeaderView, QFrame#cart QHeaderView::section {{ background: {t['surface']}; color: {t['text-muted']};
    border: none; border-bottom: 1px solid {t['border']}; }}
QLabel#clock {{ color: {t['text']}; font-weight: 600; }}
QLabel#devCap {{ color: {t['text-muted']}; }}
"""


QSS = build_qss("light")             # светлый QSS для совместимости; живой — `build_qss()`


def build_palette(name: str | None = None):
    """Палитра Qt по токенам темы: фон окон без своего QSS (страницы меню, «Смена», окна поверх) — тоже из темы."""
    from PySide6.QtGui import QColor, QPalette
    t = THEMES[name or _state["name"]]
    pal = QPalette()
    roles = {QPalette.Window: "bg", QPalette.WindowText: "text", QPalette.Base: "field_bg",
             QPalette.AlternateBase: "surface", QPalette.Text: "field_text", QPalette.Button: "btn_bg",
             QPalette.ButtonText: "btn_text", QPalette.ToolTipBase: "surface", QPalette.ToolTipText: "text",
             QPalette.Highlight: "btn_sel_bg", QPalette.HighlightedText: "btn_sel_text",
             QPalette.PlaceholderText: "text_muted", QPalette.BrightText: "red_text"}
    for role, key in roles.items():
        pal.setColor(role, QColor(t[key]))
    for role, key in ((QPalette.WindowText, "text_muted"), (QPalette.Text, "text_muted"),
                      (QPalette.ButtonText, "btn_dis_text"), (QPalette.Button, "btn_dis_bg")):
        pal.setColor(QPalette.Disabled, role, QColor(t[key]))
    return pal


def apply_theme(target=None, name: str | None = None, large: bool | None = None) -> None:
    """Применить тему и размер шрифта. `target` — QApplication или виджет (по умолчанию — приложение).
    Выбор запоминается в модуле: окна, созданные позже, берут его из `tok()` / `px()`."""
    if name is not None:
        if name not in THEMES:
            raise ValueError(f"нет темы «{name}»")
        _state["name"] = name
    if large is not None:
        _state["large"] = bool(large)
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is not None:
        app.setFont(base_font())                 # окна без своего шрифта (QMessageBox, меню, заголовки групп) берут его отсюда
        app.setPalette(build_palette())          # фон и текст окон без своего QSS — по теме, в т.ч. после смены на лету
    if target is None:
        target = app
    if target is not None:
        if not isinstance(target, QApplication):
            target.setFont(base_font())
            if app is not None and app.styleSheet():     # QSS приложения (окна без родителя) — тоже новой темы
                app.setStyleSheet(build_qss())
        target.setStyleSheet(build_qss())
