"""Действия тестера: колонки (то, что делает «жизнь» на АЗС: клиент снял/повесил кран, пропала связь, техник набрал
дозу на пульте) и оператор — только через окно: клавиши и щелчки по кнопкам, как у человека, без вызовов Station.

Действие = `Action(name, weight, can(h) -> bool, run(h, rng) -> str)`: `can` — есть ли смысл по текущему состоянию
окна (какие окна открыты, доступна ли кнопка), чтобы не тратить шаги впустую; `run` делает и возвращает короткое
описание выбора для журнала шагов. Весь выбор — только из `rng`. После каждого жеста (клавиша, щелчок) операции
окна доводятся до конца (`h.wait_idle`): рабочие потоки окна не пересекаются друг с другом и с опросом.

Модальные окна всегда закрываются: окна заказа (основание, ввод, аварийный сброс) открыты без блокировки и
закрываются Enter/Esc/кнопками из действий; вопросы QMessageBox и окно «Параметры системы» отвечает harness."""

from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ..emulator import PdeLineEmulator
from ..protocols.common import State
from . import rules


@dataclass
class Action:
    name: str
    weight: int
    can: Callable[[object], bool]
    run: Callable[[object, object], str]


def _title(nz) -> str:
    return f"ТРК {nz.pump} пист. {nz.number}"


# ====================== жесты: клавиши и щелчки ======================

def on_ws(h) -> bool:
    """Открыто «Управление» (а не главное меню)."""
    return h.ws is not None and h.menu.stack.currentWidget() is h.ws


def on_menu(h) -> bool:
    return h.menu.stack.currentWidget() is h.menu.menu_page


def modal(h):
    """Открытое окно заказа: основание, ввод или аварийный сброс."""
    ws = h.ws
    return None if ws is None else (ws.basis_dialog or ws.order_dialog or ws.emergency_dialog)


def free(h) -> bool:
    """Рабочее место доступно: ни окон заказа, ни второго окна (оверлея)."""
    return on_ws(h) and modal(h) is None and not h.ws.overlay.isVisible()


def target(h):
    """Кому идут клавиши: окну заказа, второму окну или рабочему месту."""
    m = modal(h)
    if m is not None:
        return m
    return h.ws.overlay if h.ws.overlay.isVisible() else h.ws


def press(h, key, mods=Qt.NoModifier) -> None:
    h.pump_events()                                 # окно успело стать активным — иначе не сработает Ctrl+F9
    if QApplication.activeWindow() is None:         # окно заказа закрылось — активным снова делаем «Управление»
        h.menu.activateWindow()
        h.pump_events()
    QTest.keyClick(target(h), key, mods)
    h.wait_idle()


def type_text(h, text: str) -> None:
    for ch in text:
        QTest.keyClick(target(h), ch)
    h.wait_idle()


def usable(w) -> bool:
    return w is not None and w.isVisible() and w.isEnabled()


def click(h, widget) -> bool:
    """Щелчок мышью по кнопке; недоступная или невидимая кнопка не нажимается (False)."""
    if not usable(widget):
        return False
    QTest.mouseClick(widget, Qt.LeftButton)
    h.wait_idle()
    return True


def click_row(h, pump: int) -> bool:
    row = h.ws.posts.rows.get(pump)
    if row is None or not row.isVisible():
        return False
    QTest.mouseClick(row, Qt.LeftButton)
    h.wait_idle()
    return True


def dclick_row(h, pump: int) -> bool:
    row = h.ws.posts.rows.get(pump)
    if row is None or not row.isVisible():
        return False
    QTest.mouseDClick(row, Qt.LeftButton)
    h.wait_idle()
    return True


def click_menu(h, name: str) -> bool:
    """Кнопка главного меню; «Управление» открывает окно на весь экран — тестеру нужен обычный размер."""
    if name == "Управление" and h.menu.shift.current() is None:
        # смена закрыта — кнопка «Управление» не пускает (сообщение); обезьяна всё равно заходит, чтобы проверять,
        # что и без смены отпуск невозможен (страховка Station.sales_open)
        btn = h.menu.buttons[name]
        ok = btn.isVisible() and btn.isEnabled()
        if ok:
            h.menu._show_workstation()
            h.wait_idle()
    else:
        ok = click(h, h.menu.buttons[name])
    if ok and name == "Управление":
        h.normalize()
        h.ws.tick()
    return ok


def open_settings(h, plan: dict) -> None:
    """«Настройка» -> «Параметры системы»: окно закрывается по плану (`mode`: save | price | cancel)."""
    h.settings_plan = plan
    click_menu(h, "Настройка")
    h.wait_idle()


def click_tile(h, widget) -> bool:
    """Кнопка плитки «Ещё»: открыть плитку, долистать «Далее» до страницы, где она видна, и щёлкнуть по ней."""
    panel = h.ws.panel
    if not panel.more_open:
        click(h, panel.btn_more)
    tiles = panel.tiles
    while tiles.page > 0 and click(h, tiles.btn_back):
        pass
    for _ in range(10):
        if widget in tiles.visible_buttons():
            return click(h, widget)
        if not click(h, tiles.btn_next):
            break
    return False


def open_tile_page(h, name: str) -> bool:
    """Страница из плитки «Ещё» (блокнот, акт, справка)."""
    btn = h.ws.panel.items.get(name)
    return btn is not None and click_tile(h, btn)


def choose_fuel(h, index: int = 0) -> bool:
    """В окне заказа выбрать топливо щелчком (кран не снят): человек сперва смотрит на окно — часы идут 0,5 с,
    иначе щелчок гасит защита от «хвоста щелчка»."""
    dlg = h.ws.order_dialog
    if dlg is None or not dlg.fuel_buttons:
        return False
    h.advance(0.5)
    names = list(dlg.fuel_buttons)
    return click(h, dlg.fuel_buttons[names[min(index, len(names) - 1)]])


def order_keys(h, pump: int, text: str, *, liters: bool = False, full: bool = False, accepted: str | None = None,
               basis: int | None = None, fuel: int = 0) -> None:
    """Заказ целиком: цифра поста -> Enter (или «/», F11) -> основание (Enter или цифра) -> топливо (щелчок по
    кнопке, если кран не снят; человек сначала смотрит на окно — часы идут 0,5 с, иначе щелчок гасит защита от
    «хвоста щелчка») -> ввод -> Enter."""
    press(h, Qt.Key_0 + pump)
    press(h, Qt.Key_F11 if full else (Qt.Key_Slash if liters else Qt.Key_Return))
    press(h, Qt.Key_Return if basis is None else Qt.Key_0 + basis)
    choose_fuel(h, fuel)
    if not full:
        type_text(h, text)
    dlg = h.ws.order_dialog
    if accepted is not None and dlg is not None and dlg.draft.cash:     # «Принято» есть только у наличных
        press(h, Qt.Key_Tab)
        type_text(h, accepted)
    press(h, Qt.Key_Return)


# ====================== кран, связь, пульт (колонки) ======================

def _can_lift(nz) -> bool:
    emu = nz.line.emulator
    if emu.nozzles[nz.addr].nozzle_up:
        return False
    if isinstance(emu, PdeLineEmulator):            # у стороны PDE снят может быть один рукав
        return not emu.emu.nozzles[nz.addr // 10].nozzle_up
    return True


def _lift_targets(h):
    return [n for n in h.station.nozzles if _can_lift(n)]


def _hang_targets(h):
    return [n for n in h.station.nozzles if n.line.emulator.nozzles[n.addr].nozzle_up]


def lift(h, rng) -> str:
    nz = rng.choice(_lift_targets(h))
    nz.line.emulator.lift(nz.addr)
    return _title(nz)


def hang(h, rng) -> str:
    nz = rng.choice(_hang_targets(h))
    nz.line.emulator.hang(nz.addr)
    return _title(nz)


def cut(h, rng) -> str:
    """Обрыв связи: с рукавом, с колонкой или со всей линией — что выберет rng из ещё не оборванного."""
    st = h.station
    live = [n for n in st.nozzles if not h.is_cut(n)]
    scope = rng.choice(["рукав", "колонка", "линия"])
    nz = rng.choice(live)
    if scope == "рукав":
        h.cut(nz.pump, nz.number)
        return f"рукав: {_title(nz)}"
    if scope == "колонка":
        h.cut(nz.pump)
        return f"колонка: ТРК {nz.pump}"
    h.cut_line(st.lines.index(nz.line))
    return f"линия: {nz.line.name}"


def restore(h, rng) -> str:
    st = h.station
    broken = [n for n in st.nozzles if h.is_cut(n)]
    scope = rng.choice(["рукав", "колонка", "линия", "все"])
    nz = rng.choice(broken)
    if scope == "рукав":
        h.restore(nz.pump, nz.number)
        return f"рукав: {_title(nz)}"
    if scope == "колонка":
        h.restore(nz.pump)
        return f"колонка: ТРК {nz.pump}"
    if scope == "линия":
        h.restore_line(st.lines.index(nz.line))
        return f"линия: {nz.line.name}"
    h.restore_all()
    return "вся связь"


BMU_LITERS = ("0.5", "1", "3", "5", "10", "20")


def _bmu_ready(nz) -> bool:
    """Доза с пульта возможна у АЗТ 2.0 (кран повешен/снят, состояние «0»/«1») и Искры (состояние «сброс»)."""
    if nz.order is not None:
        return False                                # доза с пульта поверх чужого заказа: имитатор Искры обнуляет налитое, учёт теряется
    proto = nz.line.s.protocol
    state = nz.line.emulator.nozzles[nz.addr].state
    return (proto == "topaz20" and state in ("0", "1")) or (proto == "iskra" and state == "5")


def bmu(h, rng) -> str:
    nz = rng.choice([n for n in h.station.nozzles if _bmu_ready(n)])
    liters = Decimal(rng.choice(BMU_LITERS))
    nz.line.emulator.bmu_preset(nz.addr, liters)
    h.bmu_nozzles[rules.key_of(nz)] = h.clock()     # доза с пульта: налив без заказа программы — не нарушение (пока не старше 5 мин)
    rules.taint(h, nz, "доза с пульта")             # и счётчик смены законно не сходится с программой (правило 11)
    return f"{_title(nz)} {liters} л"


PUMP_ACTIONS = [
    Action("снять кран", 5, lambda h: bool(_lift_targets(h)), lift),
    Action("повесить кран", 5, lambda h: bool(_hang_targets(h)), hang),
    Action("обрыв связи", 2, lambda h: any(not h.is_cut(n) for n in h.station.nozzles), cut),
    Action("восстановление связи", 3, lambda h: any(h.is_cut(n) for n in h.station.nozzles), restore),
    Action("доза с пульта", 1, lambda h: any(_bmu_ready(n) for n in h.station.nozzles), bmu),
]


# ====================== оператор: окно ======================

def _digits(rng, lo: int, hi: int) -> str:
    return "".join(str(rng.randint(0, 9)) for _ in range(rng.randint(lo, hi)))


def _sel_ok(h) -> bool:
    return h.ws.selected >= 1


def _act(name, weight, can, run) -> Action:
    return Action(name, weight, can, run)


# --- выбор поста ---

def a_select_digit(h, rng) -> str:
    pumps = h.station.pumps()
    n = rng.choice([*pumps, 0])
    press(h, Qt.Key_0 + n)
    return f"цифра {n}"


def a_select_arrow(h, rng) -> str:
    key, name = rng.choice([(Qt.Key_Up, "вверх"), (Qt.Key_Down, "вниз"), (Qt.Key_Left, "влево"),
                            (Qt.Key_Right, "вправо"), (Qt.Key_Home, "Home"), (Qt.Key_End, "End")])
    press(h, key)
    return name


def a_select_click(h, rng) -> str:
    p = rng.choice([*h.station.pumps(), 0])
    click_row(h, p)
    return f"строка {p}"


def a_row_dclick(h, rng) -> str:
    p = rng.choice(h.station.pumps())
    dclick_row(h, p)
    return f"строка {p}"


# --- заказ: открыть ---

def a_order_enter(h, rng) -> str:
    press(h, Qt.Key_Return)
    return f"ТРК {h.ws.selected}"


def a_order_button(h, rng) -> str:
    click(h, h.ws.panel.btn_order)
    return f"ТРК {h.ws.selected}"


def a_order_f11(h, rng) -> str:
    press(h, Qt.Key_F11)
    return f"ТРК {h.ws.selected}"


def a_order_slash(h, rng) -> str:
    press(h, Qt.Key_Slash)
    return f"ТРК {h.ws.selected}"


def _complete(kind):
    def run(h, rng) -> str:
        pump = rng.choice(h.station.pumps())
        n_bases = len(h.ws.bases)
        basis = None if rng.random() < 0.6 else rng.randint(1, min(9, n_bases))
        accepted = None if rng.random() < 0.7 else rng.choice(["1000", "2000", "5000"])
        fuel = rng.randint(0, 2)
        if kind == "рубли":
            text = rng.choice(["100", "200", "500", "1000", "1500", "2000", "250", "777"])
            order_keys(h, pump, text, basis=basis, accepted=accepted, fuel=fuel)
        elif kind == "литры":
            text = rng.choice(["1", "5", "10", "20", "7,5", "35", "50"])
            order_keys(h, pump, text, liters=True, basis=basis, accepted=accepted, fuel=fuel)
        else:
            order_keys(h, pump, "", full=True, basis=basis, accepted=accepted or "3000", fuel=fuel)
        return f"ТРК {pump} {kind} основание {basis or 'по умолчанию'}"
    return run


# --- основание ---

def a_basis_arrows(h, rng) -> str:
    key, name = rng.choice([(Qt.Key_Up, "вверх"), (Qt.Key_Down, "вниз"), (Qt.Key_Left, "влево"),
                            (Qt.Key_Right, "вправо")])
    press(h, key)
    return name


def a_basis_enter(h, rng) -> str:
    press(h, Qt.Key_Return)
    return ""


def a_basis_digit(h, rng) -> str:
    n = rng.randint(1, min(9, len(h.ws.basis_dialog.bases)))
    press(h, Qt.Key_0 + n)
    return f"цифра {n}"


def a_basis_click(h, rng) -> str:
    btn = rng.choice(list(h.ws.basis_dialog.buttons.values()))
    click(h, btn)
    return btn.text()


def a_basis_esc(h, rng) -> str:
    press(h, Qt.Key_Escape)
    return ""


def a_basis_cancel(h, rng) -> str:
    click(h, h.ws.basis_dialog.btn_cancel)
    return ""


# --- ввод заказа ---

def _od(h):
    return h.ws.order_dialog


def a_in_digits(h, rng) -> str:
    t = _digits(rng, 1, 6)
    type_text(h, t)
    return t


def a_in_decimal(h, rng) -> str:
    t = _digits(rng, 1, 3) + "," + _digits(rng, 1, 2)
    type_text(h, t)
    return t


def a_in_backspace(h, rng) -> str:
    n = rng.randint(1, 3)
    for _ in range(n):
        press(h, Qt.Key_Backspace)
    return f"{n}"


def a_in_junk(h, rng) -> str:
    t = rng.choice(["abc", "абв", "-+*", "!@#$", "   ", "e", "xyz"])
    type_text(h, t)
    return t


def a_in_zero(h, rng) -> str:
    type_text(h, "0")
    return "0"


def a_in_huge(h, rng) -> str:
    t = "9" * rng.randint(8, 15)
    type_text(h, t)
    return t


def a_in_f2(h, rng) -> str:
    if rng.random() < 0.5:
        press(h, Qt.Key_F2)
        return "F2"
    type_text(h, "/")
    return "/"


def a_in_full(h, rng) -> str:
    click(h, _od(h).btn_full)
    return ""


def a_in_quick(h, rng) -> str:
    btns = [b for b in _od(h).quick_buttons if usable(b)]
    b = rng.choice(btns)
    click(h, b)
    return b.text()


def a_in_fuel(h, rng) -> str:
    name = rng.choice(list(_od(h).fuel_buttons))
    click(h, _od(h).fuel_buttons[name])
    return name


def a_in_unit(h, rng) -> str:
    d = _od(h)
    click(h, rng.choice([d.btn_rub, d.btn_lit]))
    return ""


def a_in_tab(h, rng) -> str:
    press(h, Qt.Key_Tab)
    return ""


def a_in_accepted(h, rng) -> str:
    b = rng.choice([b for b in _od(h).accepted_buttons if usable(b)])
    click(h, b)
    return b.text()


def a_in_nochange(h, rng) -> str:
    click(h, _od(h).btn_no_change)
    return ""


def a_in_pad(h, rng) -> str:
    from ..ui.orderdialog import KEYPAD
    k = rng.choice(KEYPAD)
    click(h, _od(h).keypad[k])
    return k


def a_in_enter(h, rng) -> str:
    press(h, Qt.Key_Return)
    return ""


def a_in_double_enter(h, rng) -> str:
    press(h, Qt.Key_Return)
    press(h, Qt.Key_Return)
    return ""


def a_in_ok(h, rng) -> str:
    click(h, _od(h).btn_ok)
    return ""


def a_in_esc(h, rng) -> str:
    press(h, Qt.Key_Escape)
    return ""


def a_in_cancel(h, rng) -> str:
    click(h, _od(h).btn_cancel)
    return ""


def a_in_back(h, rng) -> str:
    click(h, _od(h).btn_back)
    return ""


# --- кнопки поста ---

def _btn(name):
    return lambda h: usable(getattr(h.ws.panel, name))


def _click_btn(attr, text=None):
    def run(h, rng) -> str:
        b = getattr(h.ws.panel, attr)
        label = b.text()
        click(h, b)
        return f"ТРК {h.ws.selected} «{label}»"
    return run


def a_space(h, rng) -> str:
    press(h, Qt.Key_Space)
    return f"ТРК {h.ws.selected}"


def a_f9(h, rng) -> str:
    press(h, Qt.Key_F9)
    return f"ТРК {h.ws.selected}"


def a_ctrl_f9(h, rng) -> str:
    where = ("окно заказа" if modal(h) else "второе окно" if h.ws.overlay.isVisible()
             else "плитка" if h.ws.panel.more_open else "экран")
    press(h, Qt.Key_F9, Qt.ControlModifier)
    return where


# --- «Ещё», плитка, страницы ---

def a_more(h, rng) -> str:
    click(h, h.ws.panel.btn_more)
    return "открыта" if h.ws.panel.more_open else "закрыта"


def a_more_esc(h, rng) -> str:
    press(h, Qt.Key_Escape)
    return ""


def a_tile_page_nav(h, rng) -> str:
    t = h.ws.panel.tiles
    btn = rng.choice([b for b in (t.btn_next, t.btn_back) if b in t.visible_buttons()])
    click(h, btn)
    return btn.text()


def a_tile_theme(h, rng) -> str:
    t = h.ws.panel.tiles
    btn = rng.choice([t.btn_light, t.btn_dark])
    click_tile(h, btn)
    return btn.text()


def a_tile_large(h, rng) -> str:
    click_tile(h, h.ws.panel.tiles.btn_large)
    return ""


READY_TILES = ("Блокнот оператора", "Акт технологического отпуска", "Справка по клавишам", "Чеки")


def _kassa_page(h):
    from ..ui.kassapage import KassaPage
    if not (on_ws(h) and modal(h) is None and h.ws.overlay.isVisible()):
        return None
    body = h.ws.overlay.body
    return body if isinstance(body, KassaPage) and body.service is not None else None


def a_kassa_command(h, rng) -> str:
    page = _kassa_page(h)
    btns = [b for b in (*page.commands, page.btn_refresh) if usable(b)]
    if not btns:
        return "касса занята"
    b = rng.choice(btns)
    click(h, b)
    return b.text()


def a_kassa_row(h, rng) -> str:
    page = _kassa_page(h)
    page.update_view()
    ids = page.row_ids()
    if not ids:
        return "чеков нет"
    page.select(rng.choice(ids))
    btns = [b for b in (page.btn_retry, page.btn_skip) if usable(b)]
    if not btns:
        return "строка без действий"
    b = rng.choice(btns)
    click(h, b)
    return b.text()


KASSA_FAILS = ("no_paper", "offline", "shift_24h", "fn_full")


def _emul(h):
    from ..kassa.emul import EmulKassa
    kassa = h.menu.kassa
    return kassa.kassa if kassa is not None and isinstance(kassa.kassa, EmulKassa) else None


def a_kassa_fail(h, rng) -> str:
    code = rng.choice(KASSA_FAILS)
    _emul(h).fail_next(code)
    return code


def a_tile_page(h, rng) -> str:
    name = rng.choice(READY_TILES)
    open_tile_page(h, name)
    return name


def a_sales(h, rng) -> str:
    click(h, h.ws.panel.btn_sales)
    return ""


def a_page_close(h, rng) -> str:
    if rng.random() < 0.5:
        press(h, Qt.Key_Escape)
        return "Esc"
    click(h, h.ws.overlay.back)
    return "Назад"


# --- выход, меню, параметры ---

def a_exit(h, rng) -> str:
    busy = rules.busy_pumps(h.station, h.ws.receipts)   # правило 7: до нажатия, чтобы не зависеть от самой программы
    if not click(h, h.ws.btn_exit):
        return "кнопка недоступна"
    h.add_event(rules.exit_findings(busy, on_menu(h)))
    return "в меню" if on_menu(h) else "отказ"


def a_manage(h, rng) -> str:
    click_menu(h, "Управление")
    return ""


def a_settings(h, rng) -> str:
    mode = rng.choice(["save", "save", "price", "cancel"])
    plan = {"mode": mode}
    if mode == "price":
        fuels = h.menu.config.get("fuels") or []
        plan.update(row=rng.randrange(max(1, len(fuels))),
                    price=f"{rng.randint(55, 80)},{rng.randint(0, 99):02d}")
    open_settings(h, plan)
    return mode if mode != "price" else f"price {plan['price']}"


# --- аварийный сброс ---

def _ed(h):
    return h.ws.emergency_dialog


def _manual(h) -> None:
    """Оператор вводит сумму/литры аварийного сброса «от себя»: правила 2 и 3 не требуют, чтобы они сходились."""
    h.manual_amount_pumps.add(_ed(h).nz.pump)
    rules.taint(h, _ed(h).nz, "аварийный сброс: литры «от себя»")


def a_em_liters(h, rng) -> str:
    _manual(h)
    t = _digits(rng, 1, 3) + rng.choice(["", "," + _digits(rng, 1, 2)])
    type_text(h, t)
    return t


def a_em_amount(h, rng) -> str:
    _manual(h)
    press(h, Qt.Key_Tab)
    t = _digits(rng, 1, 4)
    type_text(h, t)
    return t


def a_em_none(h, rng) -> str:
    click(h, _ed(h).btn_none)
    return ""


def a_em_over(h, rng) -> str:
    _manual(h)
    type_text(h, "999")
    return "999"


def a_em_enter(h, rng) -> str:
    press(h, Qt.Key_Return)
    return ""


def a_em_ok(h, rng) -> str:
    click(h, _ed(h).btn_ok)
    return ""


def a_em_esc(h, rng) -> str:
    press(h, Qt.Key_Escape)
    return ""


def a_em_cancel(h, rng) -> str:
    click(h, _ed(h).btn_cancel)
    return ""


def _ordering(h) -> bool:
    return on_ws(h) and h.ws.order_dialog is not None


OPERATOR_ACTIONS = [
    # выбор поста
    _act("выбор поста цифрой", 4, free, a_select_digit),
    _act("выбор поста стрелкой", 3, free, a_select_arrow),
    _act("выбор поста щелчком", 3, free, a_select_click),
    _act("двойной щелчок по посту", 1, free, a_row_dclick),
    # заказ: открыть
    _act("заказ: Enter", 5, lambda h: free(h) and _sel_ok(h), a_order_enter),
    _act("заказ: кнопка", 3, lambda h: free(h) and usable(h.ws.panel.btn_order), a_order_button),
    _act("заказ: F11", 1, lambda h: free(h) and _sel_ok(h), a_order_f11),
    _act("заказ: слэш", 1, lambda h: free(h) and _sel_ok(h), a_order_slash),
    _act("заказ целиком: рубли", 8, free, _complete("рубли")),
    _act("заказ целиком: литры", 3, free, _complete("литры")),
    _act("заказ целиком: полный бак", 2, free, _complete("бак")),
    # основание
    _act("основание: стрелки", 2, lambda h: on_ws(h) and h.ws.basis_dialog is not None, a_basis_arrows),
    _act("основание: Enter", 3, lambda h: on_ws(h) and h.ws.basis_dialog is not None, a_basis_enter),
    _act("основание: цифра", 2, lambda h: on_ws(h) and h.ws.basis_dialog is not None, a_basis_digit),
    _act("основание: щелчок", 2, lambda h: on_ws(h) and h.ws.basis_dialog is not None, a_basis_click),
    _act("основание: Esc", 2, lambda h: on_ws(h) and h.ws.basis_dialog is not None, a_basis_esc),
    _act("основание: Отмена", 1, lambda h: on_ws(h) and h.ws.basis_dialog is not None, a_basis_cancel),
    # ввод заказа
    _act("ввод: цифры", 4, _ordering, a_in_digits),
    _act("ввод: дробное", 2, _ordering, a_in_decimal),
    _act("ввод: Backspace", 2, _ordering, a_in_backspace),
    _act("ввод: мусор", 2, _ordering, a_in_junk),
    _act("ввод: ноль", 1, _ordering, a_in_zero),
    _act("ввод: огромное число", 1, _ordering, a_in_huge),
    _act("ввод: F2 и слэш", 2, _ordering, a_in_f2),
    _act("ввод: полный бак", 1, lambda h: _ordering(h) and usable(_od(h).btn_full), a_in_full),
    _act("ввод: быстрая сумма", 2,
         lambda h: _ordering(h) and any(usable(b) for b in _od(h).quick_buttons), a_in_quick),
    _act("ввод: топливо", 1, lambda h: _ordering(h) and bool(_od(h).fuel_buttons), a_in_fuel),
    _act("ввод: рубли или литры", 1, _ordering, a_in_unit),
    _act("ввод: Tab", 1, _ordering, a_in_tab),
    _act("ввод: принято кнопкой", 1,
         lambda h: _ordering(h) and any(usable(b) for b in _od(h).accepted_buttons), a_in_accepted),
    _act("ввод: без сдачи", 1, lambda h: _ordering(h) and usable(_od(h).btn_no_change), a_in_nochange),
    _act("ввод: экранная клавиатура", 2, _ordering, a_in_pad),
    _act("ввод: Enter", 5, _ordering, a_in_enter),
    _act("ввод: двойной Enter", 1, _ordering, a_in_double_enter),
    _act("ввод: Оформить", 2, _ordering, a_in_ok),
    _act("ввод: Esc", 2, _ordering, a_in_esc),
    _act("ввод: Отмена", 1, _ordering, a_in_cancel),
    _act("ввод: Основание", 1, _ordering, a_in_back),
    # операции поста
    _act("Пуск: пробел", 6, free, a_space),
    _act("Пуск: кнопка", 3, lambda h: free(h) and _btn("btn_start")(h), _click_btn("btn_start")),
    _act("Стоп: F9", 2, free, a_f9),
    _act("Стоп: кнопка", 2, lambda h: free(h) and _btn("btn_stop")(h), _click_btn("btn_stop")),
    _act("Отменить заказ / аварийный сброс", 4,
         lambda h: free(h) and _btn("btn_cancel_order")(h), _click_btn("btn_cancel_order")),
    _act("Долив", 3, lambda h: free(h) and _btn("btn_resume")(h), _click_btn("btn_resume")),
    _act("Отключить / Включить", 1, lambda h: free(h) and _btn("btn_off")(h), _click_btn("btn_off")),
    _act("Стоп все: кнопка", 1, free, _click_btn("btn_stop_all")),
    _act("Стоп все: Ctrl+F9", 1, on_ws, a_ctrl_f9),
    _act("Старт все", 2, free, _click_btn("btn_start_all")),
    # аварийный сброс
    _act("аварийный: литры", 3, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_liters),
    _act("аварийный: сумма", 1, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_amount),
    _act("аварийный: налива не было", 2, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_none),
    _act("аварийный: больше заказа", 1, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_over),
    _act("аварийный: Enter", 4, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_enter),
    _act("аварийный: Записать", 1, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_ok),
    _act("аварийный: Esc", 1, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_esc),
    _act("аварийный: Отмена", 1, lambda h: on_ws(h) and h.ws.emergency_dialog is not None, a_em_cancel),
    # «Ещё», плитка, страницы
    _act("Ещё", 2, lambda h: free(h) and usable(h.ws.panel.btn_more), a_more),
    _act("Ещё: Esc", 1, lambda h: free(h) and h.ws.panel.more_open, a_more_esc),
    _act("плитка: далее / назад", 2,
         lambda h: free(h) and h.ws.panel.more_open and any(
             b in h.ws.panel.tiles.visible_buttons() for b in (h.ws.panel.tiles.btn_next, h.ws.panel.tiles.btn_back)),
         a_tile_page_nav),
    _act("плитка: тема", 1, lambda h: free(h) and h.ws.panel.more_open, a_tile_theme),
    _act("плитка: крупный шрифт", 1, lambda h: free(h) and h.ws.panel.more_open, a_tile_large),
    _act("плитка: страница", 2, free, a_tile_page),
    _act("страница: продажи", 1, lambda h: free(h) and usable(h.ws.panel.btn_sales), a_sales),
    _act("страница: закрыть", 4, lambda h: on_ws(h) and modal(h) is None and h.ws.overlay.isVisible(), a_page_close),
    # касса
    _act("Чек", 3, lambda h: free(h) and _btn("btn_receipt")(h), _click_btn("btn_receipt")),
    _act("Без чека", 2, lambda h: free(h) and _btn("btn_no_receipt")(h), _click_btn("btn_no_receipt")),
    _act("касса: команда", 3, lambda h: _kassa_page(h) is not None, a_kassa_command),
    _act("касса: строка чека", 2, lambda h: _kassa_page(h) is not None, a_kassa_row),
    _act("касса: отказ", 1, lambda h: on_ws(h) and _emul(h) is not None, a_kassa_fail),
    # выход, меню, параметры
    _act("Выход", 1, lambda h: free(h) and usable(h.ws.btn_exit), a_exit),
    _act("Управление", 4, on_menu, a_manage),
    _act("Параметры системы", 2, on_menu, a_settings),
]

# ====================== сценарии: целая продажа за один шаг ======================
# Случайные нажатия почти не доводят налив до конца, и правила денег и топлива нечего сверять. Сценарий делает то, что
# оператор с клиентом: пост -> основание -> сумма/литры/полный бак (для наличных «Принято») -> «Пуск» -> кран нужного
# рукава -> налив -> кран на место -> при недоливе «Отменить заказ» или «Долив». Всё через окно; выбор — из rng.

def _sale_pumps(h) -> list[int]:
    st = h.station
    out = []
    for pump in st.pumps():
        nzs = [n for n in st.nozzles if n.pump == pump]
        if pump in st.disabled or pump in st.needs_check or any(n.order is not None for n in nzs):
            continue
        if h.ws is not None and h.ws.receipts is not None and h.ws.receipts.waiting(pump) is not None:
            continue                                # пост ждёт «Чек» / «Без чека» за прошлый налив
        if all(n.status.state in (State.IDLE, State.CALLING, State.OFFLINE) for n in nzs) and any(
                n.status.state != State.OFFLINE and not h.is_cut(n) for n in nzs):
            out.append(pump)
    return out


def _sale_can(h) -> bool:
    return free(h) and bool(_sale_pumps(h))


def _wait_fill(h, nz, limit: int = 45) -> None:
    """Ждать, пока рукав дольёт (до `limit` секунд виртуального времени)."""
    for _ in range(limit):
        h.advance(1.0)
        if not rules.emu_info(nz).fueling and nz.status.state != State.FUELING:
            return


def _lift_for_sale(h, nz) -> bool:
    emu = nz.line.emulator
    if emu.nozzles[nz.addr].nozzle_up:
        return True
    if not _can_lift(nz):
        return False
    emu.lift(nz.addr)
    return True


def _close_sale(h, rng, nz) -> str:
    """Закрыть продажу как оператор: недолив — «Долив» (кран снова снять, долить, повесить) или «Отменить заказ»."""
    ws = h.ws
    how = []
    for _ in range(4):
        if nz.order is None:
            break
        if usable(ws.panel.btn_resume) and rng.random() < 0.4:
            click(h, ws.panel.btn_resume)
            how.append("долив")
            if _lift_for_sale(h, nz):
                _wait_fill(h, nz)
                nz.line.emulator.hang(nz.addr)
            h.advance(1.5)
        else:
            if usable(ws.panel.btn_cancel_order):
                click(h, ws.panel.btn_cancel_order)
                how.append("отмена")
            h.advance(1.0)
    return "+".join(how)


def _sale(h, rng, mode: str) -> str:
    st, ws = h.station, h.ws
    pump = rng.choice(_sale_pumps(h))
    press(h, Qt.Key_0 + pump)
    if pump in st.blocked:                                  # «Старт» на заблокированном посту
        click(h, ws.panel.btn_stop)
        h.advance(0.5)
        if pump in st.blocked:
            return f"ТРК {pump} заблокирована"
    kind = rng.choice(["рубли", "рубли", "литры", "бак"])
    basis = None
    if mode == "tech":
        basis = next(i for i, b in enumerate(ws.bases) if b.tech) + 1
        kind = "литры"
    elif mode == "auto":                                    # основание со сроком: продажу закроет программа
        basis = next(i for i, b in enumerate(ws.bases) if "close_timeout" in st.payments.get(b.name, {})) + 1
        kind = rng.choice(["рубли", "литры"])
    accepted = rng.choice([None, "5000", "5000"])
    fuel = rng.randint(0, 2)
    if kind == "рубли":
        text = rng.choice(["100", "200", "300", "500", "777", "1000"])
        order_keys(h, pump, text, basis=basis, accepted=accepted, fuel=fuel)
    elif kind == "литры":
        text = rng.choice(["2", "5", "10", "7,5", "20"])
        order_keys(h, pump, text, liters=True, basis=basis, accepted=accepted, fuel=fuel)
    else:
        text = "бак"
        order_keys(h, pump, "", full=True, basis=basis, accepted="3000", fuel=fuel)
    nz = next((n for n in st.nozzles if n.pump == pump and n.order is not None), None)
    label = f"ТРК {pump} {kind} {text}"
    if nz is None:
        return label + ": заказ не оформлен"
    before = h.emu_total_l(nz)                              # суммарник до налива: «налито на самом деле»
    press(h, Qt.Key_Space)
    h.advance(0.5)
    if not _lift_for_sale(h, nz):
        return label + ": кран занят"
    if mode in ("under", "auto"):
        h.advance(rng.randint(4, 10) * 0.25)                # повесили раньше времени
        nz.line.emulator.hang(nz.addr)
    elif mode == "emergency":
        h.advance(rng.randint(2, 8) * 0.5)
        h.cut(pump)                                         # посреди налива пропала связь
        h.advance(1.0)
        emu = nz.line.emulator
        emu.tick()                                          # колонка налила, пока связи не было
        if emu.nozzles[nz.addr].nozzle_up:
            emu.hang(nz.addr)                               # клиент повесил кран: на дисплее итог
        real = (h.emu_total_l(nz) - before).quantize(Decimal("0.01"), ROUND_DOWN)
        h.advance(0.5)
        click(h, ws.panel.btn_cancel_order)                 # «Аварийный сброс заказа»
        if ws.emergency_dialog is not None:
            if rng.random() < 0.8:                          # оператор верно списал с дисплея то, что налито
                if real > 0:
                    type_text(h, f"{real:f}".replace(".", ","))
                    h.emergency_real[rules.key_of(nz)] = real
                else:
                    click(h, ws.emergency_dialog.btn_none)
            else:                                           # или ошибся / ввёл от себя
                h.manual_amount_pumps.add(pump)
                rules.taint(h, nz, "аварийный сброс: литры «от себя»")
                if rng.random() < 0.8:
                    type_text(h, _digits(rng, 1, 2) + rng.choice(["", "," + _digits(rng, 1, 2)]))
                else:
                    click(h, ws.emergency_dialog.btn_none)
            press(h, Qt.Key_Return)
        h.restore(pump)
        h.advance(5.0)
        if nz.line.emulator.nozzles[nz.addr].nozzle_up:
            nz.line.emulator.hang(nz.addr)
        h.advance(3.0)
        for _ in range(8):                                  # связь вернулась: закрыть налив и нажать «Старт»
            if pump not in st.needs_check:
                break
            if usable(ws.panel.btn_cancel_order):
                click(h, ws.panel.btn_cancel_order)
            if ws.panel.btn_stop.text() == "Старт":
                click(h, ws.panel.btn_stop)
            h.advance(2.0)
        return label + " аварийный сброс"
    else:
        _wait_fill(h, nz)
        nz.line.emulator.hang(nz.addr)
    h.advance(1.5)
    if mode == "auto":                                      # оператор ничего не нажимает; иногда вмешивается под конец
        h.advance(rng.choice([2.0, 3.0, 3.5, 8.0, 8.0, 8.0]))
    return label + " " + (_close_sale(h, rng, nz) or "закрыта сама")


def a_sale_full(h, rng) -> str:
    return _sale(h, rng, "full")


def a_sale_under(h, rng) -> str:
    return _sale(h, rng, "under")


def a_sale_auto(h, rng) -> str:
    return _sale(h, rng, "auto")


def a_sale_emergency(h, rng) -> str:
    return _sale(h, rng, "emergency")


def a_sale_tech(h, rng) -> str:
    return _sale(h, rng, "tech")


SCENARIO_ACTIONS = [
    Action("продажа: полная", 10, _sale_can, a_sale_full),
    Action("продажа: недолив", 5, _sale_can, a_sale_under),
    Action("продажа: недолив без оператора", 3, _sale_can, a_sale_auto),
    Action("продажа: обрыв связи и аварийный сброс", 2, _sale_can, a_sale_emergency),
    Action("продажа: технологический отпуск", 2, _sale_can, a_sale_tech),
]

# ====================== смена: из главного меню ======================
# Окно «Смена» — в главном меню: из «Управления» выходим обычным «Выходом» (отказ из-за операций — действие ничего
# не делает), щёлкаем «Смена», действуем, возвращаемся в «Управление». Ответы окон смены (Z, открытие, движение
# наличных, цены) — по плану действия `h.shift_plan` или из rng (harness._hook_questions).

def _menu_reachable(h) -> bool:
    return on_menu(h) or (free(h) and usable(h.ws.btn_exit))


def _shift_open(h) -> bool:
    return h.menu.shift.is_open


def _wait_shift(h, page) -> bool:
    """Шаги окна «Смена» идут в рабочем потоке и в службе кассы — дождаться их (реальные секунды)."""
    end = time.monotonic() + h.wait_limit
    while page.busy:
        if not h.wait_idle():
            return False
        if time.monotonic() > end:
            h.hung = True
            h.add_error(rules.Finding(1, f"Зависание: окно «Смена» ({page.operation}) не закончило за "
                                         f"{h.wait_limit:g} с", {"limit_s": h.wait_limit}))
            return False
        time.sleep(0.002)
    return True


def to_shift_page(h):
    """«Управление» -> «Выход» -> «Смена». None — выход отказан (идут операции): ничего не делаем."""
    if on_ws(h):
        busy = rules.busy_pumps(h.station, h.ws.receipts)   # правило 7 — как у действия «Выход»
        click(h, h.ws.btn_exit)
        h.add_event(rules.exit_findings(busy, on_menu(h)))
        if not on_menu(h):
            return None
    click_menu(h, "Смена")
    h.normalize()
    return h.menu.shift_page


def back_to_ws(h) -> None:
    """Из окна «Смена» (отчёт или главная страница) — в главное меню и снова в «Управление»."""
    page = h.menu.shift_page
    if page is not None and h.menu.stack.currentWidget() is page:
        if page.inner.currentWidget() is page.reports_page:
            click(h, page.reports_page.btn_back)
        click(h, page.btn_back)
    click_menu(h, "Управление")


def _shift_do(h, plan: dict, button: str) -> str:
    """Окно «Смена»: кнопка `button` с ответами по плану (заданный заранее `h.shift_plan` — главнее), назад."""
    h.shift_plan, h.shift_info = {**plan, **h.shift_plan}, []
    page = to_shift_page(h)
    if page is None:
        h.shift_plan = {}
        return "выход отказан — идут операции"
    try:
        click(h, getattr(page, button))
        _wait_shift(h, page)
    finally:
        h.shift_plan = {}
        back_to_ws(h)
    return "; ".join(" ".join(t.split()) for t in h.shift_info)[:200]


def a_shift_close(h, rng) -> str:
    z = h.shift_plan.get("z") or rng.choice(["yes", "no"])
    text = _shift_do(h, {"z": z}, "btn_close")
    state = "закрыта" if not h.menu.shift.is_open else "открыта"
    return f"Z {'ДА' if z == 'yes' else 'НЕТ'}: смена {state}" + (f" ({text})" if text else "")


def a_shift_open(h, rng) -> str:
    text = _shift_do(h, {}, "btn_open")
    return ("открыта" if h.menu.shift.is_open else "не открыта") + (f" ({text})" if text else "")


def a_prices(h, rng) -> str:
    fuels = h.menu.config.get("fuels") or []
    row = rng.randrange(max(1, len(fuels)))
    price = f"{rng.randint(50, 149)},{rng.randint(0, 99):02d}"
    text = _shift_do(h, {"price_row": row, "price": price}, "btn_prices")
    name = fuels[row].get("name") if row < len(fuels) else "?"
    return f"{name} {price}" + (f": {text}" if text else "")


def a_cash(h, rng) -> str:
    text = _shift_do(h, {}, "btn_cash")
    return text or "движение наличных"


def _has_shift(h) -> bool:
    return h.menu.shift.current() is not None or h.menu.shift.sj.last_closed() is not None


def a_shift_reports(h, rng) -> str:
    """«Смена» -> «Отчёты»: все отчёты списка по очереди (щелчок по строке), «Назад». Не построенные — в описание."""
    page = to_shift_page(h)
    if page is None:
        return "выход отказан — идут операции"
    bad = []
    try:
        if not click(h, page.btn_reports):
            return "«Отчёты» недоступны"
        rp = page.reports_page
        for row in range(rp.reports.count()):
            item = rp.reports.item(row)
            rect = rp.reports.visualItemRect(item)
            if rect.isEmpty():
                rp.reports.setCurrentRow(row)
            else:
                QTest.mouseClick(rp.reports.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
            h.wait_idle()
            if rp.info_label.text():
                bad.append(f"{item.text()}: {rp.info_label.text()}")
        shown = rp.reports.count()
    finally:
        back_to_ws(h)
    return "; ".join(bad)[:200] if bad else f"отчётов: {shown}"


SHIFT_ACTIONS = [
    Action("смена: закрыть", 1, lambda h: _menu_reachable(h) and _shift_open(h), a_shift_close),
    Action("смена: открыть", 8, lambda h: _menu_reachable(h) and not _shift_open(h), a_shift_open),
    Action("смена: цены ГСМ", 1, lambda h: _menu_reachable(h) and not _shift_open(h), a_prices),
    Action("смена: движение наличных", 1, lambda h: _menu_reachable(h) and _shift_open(h), a_cash),
    Action("смена: отчёты", 1, lambda h: _menu_reachable(h) and _has_shift(h), a_shift_reports),
]

ALL_ACTIONS = PUMP_ACTIONS + OPERATOR_ACTIONS + SCENARIO_ACTIONS + SHIFT_ACTIONS

PROFILES = ("chaos", "realistic", "mixed")
# realistic: в основном продажи; остальное — редко. Исключения: то, что возвращает рабочее место в строй
_KEEP = {"восстановление связи": 0.5, "Старт все": 0.5, "Управление": 1.0}


def profile_actions(profile: str) -> list[Action]:
    """Набор действий с весами профиля: chaos — только случайные нажатия и колонки (как было до сценариев);
    mixed — всё, сценарии втрое весомее; realistic — в основном сценарные продажи и редкие сбои."""
    from dataclasses import replace
    if profile == "chaos":
        return [a for a in ALL_ACTIONS if a not in SCENARIO_ACTIONS]
    if profile == "mixed":
        return [replace(a, weight=a.weight * 3) if a in SCENARIO_ACTIONS else a for a in ALL_ACTIONS]
    if profile == "realistic":
        weights = {"продажа: полная": 40, "продажа: недолив": 15, "продажа: недолив без оператора": 10, "продажа: обрыв связи и аварийный сброс": 2,
                   "продажа: технологический отпуск": 5, "смена: закрыть": 0.1, "смена: открыть": 3,
                   "смена: цены ГСМ": 0.1, "смена: движение наличных": 0.1,
                   "смена: отчёты": 0.1}
        out = []
        for a in ALL_ACTIONS:
            w = weights.get(a.name, _KEEP.get(a.name, a.weight * 0.06))
            out.append(replace(a, weight=w))
        return out
    raise KeyError(f"нет профиля «{profile}»: {', '.join(PROFILES)}")
