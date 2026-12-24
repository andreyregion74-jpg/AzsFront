"""Правила тестера: каждое — функция `(harness) -> list[Finding]`. Нарушение правила = находка.

Номера правил — см. `docs/monkey.md`. Правила 6, 7 и 9 (отказ
«Старт») проверяются в момент события (окончание «Стоп все», нажатие «Выход» или «Старт»): стенд кладёт находки в
`harness.events`, а правило отдаёт их при очередной проверке."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation

from ..controller import AFTER_EMERGENCY_CHECK, EMERGENCY_CHECK
from ..protocols.common import PresetKind, State, money

MAX_W, MAX_H = 1280, 1024            # правило 8: рабочее место должно помещаться в такое окно
FUEL_EPS = Decimal("0.02")           # правило 2: допуск суммарника имитатора и журнала, л
ZERO = Decimal(0)
BMU_MAX_AGE = 300.0                  # правило 5: доза с пульта без заказа допустима не дольше 5 виртуальных минут


@dataclass
class Finding:
    rule: int                        # номер правила из спецификации
    text: str                        # что нарушено, по-русски
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


# ====================== что видно на имитаторе ======================

# коды состояний имитаторов по протоколам (см. azsfront/emulator.py)
_FUELING = {"topaz20": ("3",), "iskra": ("3",), "pde": ("3",), "livny": ("3",)}              # идёт налив
_ARMED = {"topaz20": ("2", "3"), "iskra": ("1", "3"), "pde": ("3",), "livny": ("2", "3")}        # доза разрешена или налив
_QUIET = {"topaz20": ("0", "1"), "iskra": ("5",), "pde": ("0", "1", "2"), "livny": ("0",)}   # колонка свободна, итогов не ждёт


@dataclass
class Emu:
    state: str
    fueling: bool            # льёт прямо сейчас (суммарник растёт)
    armed: bool              # доза разрешена или налив
    quiet: bool              # свободна: ничего не ждёт от программы
    dispensed: Decimal       # налито в текущей транзакции рукава


def emu_info(nz) -> Emu:
    """Рукав в имитаторе глазами правил. У PDE на стороне несколько рукавов, а транзакция одна (рукав `cur_hose`):
    для остальных рукавов стороны колонка «свободна», налитое — ноль."""
    proto = nz.line.s.protocol
    emu = nz.line.emulator
    if proto == "pde":
        side = emu.emu.nozzles[nz.addr // 10]
        if side.cur_hose != nz.addr % 10:
            return Emu("1", False, False, True, ZERO)
        m = side
        up = side.nozzle_up and side.hose == side.cur_hose
    else:
        m = emu.nozzles[nz.addr]
        up = True
    st = str(m.state)
    return Emu(st, st in _FUELING[proto] and up, st in _ARMED[proto], st in _QUIET[proto], m.dispensed)


def key_of(nz) -> tuple[str, int]:
    return (nz.line.name, nz.addr)


def sent_order(nz) -> bool:
    """Заказ ушёл в линию (удержанный до «Пуск» — нет)."""
    return nz.order is not None and not nz.order.held


# ====================== журнал и суммарники ======================

@dataclass
class Epoch:
    """Станция («Параметры» -> «Сохранить» пересоздаёт её и имитаторы: суммарники начинаются заново, журнал
    остаётся): суммарники имитаторов и последняя строка журнала в момент создания."""
    station: object
    journal_id: int
    totals: dict


def make_epoch(h, station) -> Epoch:
    with h.journal.lock:
        last = h.journal.db.execute("SELECT COALESCE(MAX(id), 0) FROM fills").fetchone()[0]
    return Epoch(station, int(last), {key_of(n): h.emu_total_l(n) for n in station.nozzles})


def _dec(x) -> Decimal | None:
    try:
        return Decimal(x) if x not in ("", None) else None
    except InvalidOperation:
        return None


class Ledger:
    """Журнал текущей станции, прочитанный целиком на каждой проверке (строк сотни): заодно видны удалённые и
    исправленные задним числом строки. Сумма литров по рукавам — без аварийных записей (их литры ввёл оператор)."""

    def __init__(self, epoch: Epoch):
        self.station, self.epoch = epoch.station, epoch
        self.rows: list[dict] = []
        self.checked: dict[int, tuple] = {}             # id -> содержимое строки, уже проверенное правилом 3
        self.liters: dict[tuple, Decimal] = {}
        self.emergency: dict[tuple, int] = {}           # аварийных записей по рукаву
        self.absorbed: dict[tuple, int] = {}            # из них уже «принятых» к сведению правилом 2
        self.adj: dict[tuple, Decimal] = {}             # допустимое расхождение по рукаву (литры ввёл оператор)

    def sync(self, h) -> None:
        with h.journal.lock:
            cur = h.journal.db.execute("SELECT * FROM fills WHERE id > ? ORDER BY id", (self.epoch.journal_id,))
            cols = [c[0] for c in cur.description]
            self.rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        self.liters, self.emergency = {}, {}
        for r in self.rows:
            key = (r["line"], r["addr"])
            if r["counter_check"] == EMERGENCY_CHECK:
                self.emergency[key] = self.emergency.get(key, 0) + 1
            else:
                self.liters[key] = self.liters.get(key, ZERO) + (_dec(r["volume"]) or ZERO)


def ledger(h) -> Ledger:
    st = h.station
    led = h.ledger
    if led is None or led.station is not st:
        epoch = next((e for e in h.epochs if e.station is st), None) or make_epoch(h, st)
        led = h.ledger = Ledger(epoch)
    led.sync(h)
    return led


# ====================== правила ======================

def check_exceptions(h) -> list[Finding]:
    """Правило 1: необработанные исключения (слоты Qt, потоки, операции окна) и зависания. Находки копятся в
    harness.errors его перехватчиками (sys.excepthook, threading.excepthook, stderr, wait_idle) и отдаются один раз."""
    return h.take_errors()


def check_fuel(h) -> list[Finding]:
    """Правило 2: топливо не теряется. Для каждого рукава прирост суммарника имитатора с создания станции = литры
    журнала по рукаву (без аварийных записей) + налитое в ещё открытом (отправленном) заказе, ± 0,02 л.
    Проверяется, когда рукав не наливает; рукав без отправленного заказа — только если колонка свободна (иначе это
    доза с пульта или налив поста «требует проверки», который программа ещё не закрыла).

    Аварийный сброс: литры в записи ввёл оператор с дисплея, поэтому расхождение допускается, а запись с пометкой
    обязана быть (правило 9). Пока пост «требует проверки», рукав с аварийной записью не проверяется; когда
    оператор нажал «Старт», расхождение на этот момент принимается как допустимое и дальше сверка идёт от него."""
    led = ledger(h)
    out: list[Finding] = []
    for nz in h.station.nozzles:
        info = emu_info(nz)
        if info.fueling or not (sent_order(nz) or info.quiet):
            continue
        key = key_of(nz)
        base = led.epoch.totals.get(key)
        if base is None:
            continue
        moved = h.emu_total_l(nz) - base
        booked = led.liters.get(key, ZERO)
        open_l = info.dispensed if sent_order(nz) else ZERO
        diff = moved - booked - open_l
        fresh = led.emergency.get(key, 0) > led.absorbed.get(key, 0)
        if fresh and nz.pump in h.station.needs_check:
            continue                                # оператор проверяет колонку и сверяет запись с дисплея
        if fresh:
            # аварийная запись закрыта «Стартом»: расхождение допустимо, но в разумных границах — не отрицательное
            # (в журнале больше, чем налито) и не больше налитого вообще; а если оператор (сценарий) ввёл верные
            # литры с дисплея, то расхождение — либо эти литры (налив так и остался без записи программы), либо
            # ноль (колонка передала налив, и он записан «после аварийного сброса»). Сверяется прирост расхождения
            # с прошлой поправки: прошлый сброс на этом рукаве мог законно оставить налив без записи
            real = h.emergency_real.pop(key, None)
            step = diff - led.adj.get(key, ZERO)
            bad = step < -FUEL_EPS or diff > moved + FUEL_EPS
            if real is not None and abs(step) > FUEL_EPS and abs(step - real) > FUEL_EPS:
                bad = True
            if bad:
                out.append(Finding(2, f"Топливо ТРК {nz.pump} пист. {nz.number}: после аварийного сброса расхождение "
                                      f"{step} л (всего {diff} л; налито с начала {moved} л, введено верно: "
                                      f"{'—' if real is None else real} л)",
                                   {"pump": nz.pump, "nozzle": nz.number, "adj": str(diff), "step": str(step),
                                    "moved": str(moved), "typed_real": None if real is None else str(real)}))
            led.adj[key] = diff
            led.absorbed[key] = led.emergency[key]
        diff -= led.adj.get(key, ZERO)
        if abs(diff) > FUEL_EPS:
            what = "потеряно (в журнале меньше)" if diff > 0 else "в журнале больше, чем налито"
            out.append(Finding(2, f"Топливо ТРК {nz.pump} пист. {nz.number}: {what} {abs(diff)} л — суммарник "
                                  f"имитатора вырос на {moved} л, в журнале {booked} л, в открытом заказе {open_l} л",
                               {"pump": nz.pump, "nozzle": nz.number, "total_moved": str(moved),
                                "journal": str(booked), "open_order": str(open_l), "diff": str(diff),
                                "emu_state": info.state, "has_order": nz.order is not None,
                                "emergency_rows": led.emergency.get(key, 0)}))
    return out


def check_money(h) -> list[Finding]:
    """Правило 3: деньги в каждой новой строке журнала. Сумма = литры × цена, HALF_UP до копеек (у аварийной записи
    сумму вводит оператор); с предоплатой возврат = предоплата − сумма и не отрицателен; при «Принято» принято не
    меньше суммы заказа (сдача не отрицательна)."""
    led = ledger(h)
    out: list[Finding] = []
    rows = [r for r in led.rows if led.checked.get(r["id"]) != tuple(r.values())]
    led.checked = {r["id"]: tuple(r.values()) for r in led.rows}
    for r in rows:
        vol, price, amount = _dec(r["volume"]), _dec(r["price"]), _dec(r["amount"])
        prepaid, refund, accepted = _dec(r["prepaid"]), _dec(r["refund"]), _dec(r["accepted"])
        where = f"ТРК {r['pump']} пист. {r['nozzle']} (строка {r['id']})"
        info = {"row": {k: r[k] for k in ("id", "pump", "nozzle", "volume", "price", "amount", "prepaid", "refund",
                                          "accepted", "preset_kind", "preset_value", "counter_check", "payment")}}
        if vol is None or price is None or amount is None:
            out.append(Finding(3, f"{where}: в строке журнала нет числа (литры/цена/сумма)", info))
            continue
        want = money(vol * price)
        emergency = r["counter_check"] == EMERGENCY_CHECK
        manual = emergency and r["pump"] in h.manual_amount_pumps       # оператор ввёл сумму или литры «от себя»
        if not emergency and amount != want:
            out.append(Finding(3, f"{where}: сумма {amount} ₽, а {vol} л × {price} ₽ = {want} ₽", info))
        elif emergency and not manual and abs(amount - vol * price) > price * Decimal("0.005") + Decimal("0.01"):
            # окно само считает сумму по введённым литрам (и наоборот): расхождение больше полукопейки на литр
            out.append(Finding(3, f"{where}: аварийная запись: сумма {amount} ₽, а {vol} л × {price} ₽ = {want} ₽ "
                                  f"(одно поле окно считает из другого)", info))
        if prepaid is not None:
            if refund is None or refund != prepaid - amount:
                out.append(Finding(3, f"{where}: возврат {r['refund'] or '—'} ₽, а предоплата {prepaid} − сумма "
                                      f"{amount} = {prepaid - amount} ₽", info))
            elif refund < 0 and not manual:         # отрицательный возврат допустим, лишь когда оператор ввёл сумму сам
                out.append(Finding(3, f"{where}: сумма {amount} ₽ больше предоплаты {prepaid} ₽ (возврат {refund} ₽)",
                                   info))
        if r["auto_closed"] == "1" and r["refund_done"]:
            out.append(Finding(3, f"{where}: закрыто программой, а возврат отмечен сделанным ({r['refund_done']})", info))
        if accepted is not None:
            total = prepaid
            if total is None and r["preset_kind"] == PresetKind.VOLUME.value and _dec(r["preset_value"]) is not None:
                total = money(_dec(r["preset_value"]) * price)
            if total is not None and accepted < total:
                out.append(Finding(3, f"{where}: принято {accepted} ₽ меньше суммы заказа {total} ₽ "
                                      f"(сдача {accepted - total} ₽)", info))
    return out


def check_invisible_order(h) -> list[Finding]:
    """Правило 4: у поста с заказом строка поста показывает текст заказа, а если пост чёрный/заблокирован — подсказку;
    у выбранного поста кнопка «Отменить заказ»/«Аварийный сброс» доступна, пока заказ не наливается."""
    from ..ui.postmodel import PostColor
    ws = h.ws
    if ws is None:
        return []
    out: list[Finding] = []
    st = h.station
    for pump in st.pumps():
        nozzles = [n for n in st.nozzles if n.pump == pump]
        ordered = next((n for n in nozzles if n.order is not None), None)
        if ordered is None:
            continue
        row = ws.posts.rows.get(pump)
        view = ws.posts.view_of(pump)
        if row is None or view is None:
            out.append(Finding(4, f"ТРК {pump}: заказ есть, а строки поста на экране нет", {"pump": pump}))
            continue
        text, hint = row.order.text().strip(), view.problem.strip()
        if not text and not (view.color in (PostColor.BLOCKED, PostColor.OFFLINE) and hint):
            out.append(Finding(4, f"ТРК {pump}: у пистолета {ordered.number} есть заказ ({ordered.order.kind.value} "
                                  f"{ordered.order.value}), а пост его не показывает (цвет «{view.color.value}», "
                                  f"подсказка «{hint}»)",
                               {"pump": pump, "color": view.color.value, "hint": hint}))
        if ws.selected == pump and not any(n.status.state == State.FUELING for n in nozzles):
            btn = ws.panel.btn_cancel_order
            if not btn.isEnabled():
                out.append(Finding(4, f"ТРК {pump}: заказ не наливается, а кнопка «{btn.text()}» недоступна",
                                   {"pump": pump, "button": btn.text()}))
    return out


def check_dose_without_order(h) -> list[Finding]:
    """Правило 5: рукав имитатора в состоянии «доза разрешена»/«налив» без заказа в программе — только на посту
    «требует проверки» (программа сама снимает дозу) или после дозы с пульта колонки (`h.bmu_nozzles`: рукав ->
    когда доза задана). Исключение для дозы с пульта не вечное: через `BMU_MAX_AGE` виртуальных секунд (5 минут)
    рукав всё ещё с дозой и без заказа — находка (программа так и не сняла и не закрыла её)."""
    out: list[Finding] = []
    st = h.station
    for nz in st.nozzles:
        info = emu_info(nz)
        key = key_of(nz)
        if info.quiet:
            h.bmu_nozzles.pop(key, None)            # доза с пульта кончилась — колонка свободна
        if not info.armed or nz.order is not None or nz.pump in st.needs_check:
            continue
        since = h.bmu_nozzles.get(key)
        age = None if since is None else h.clock() - since
        if age is not None and age <= BMU_MAX_AGE:
            continue
        why = "" if age is None else f" (доза с пульта висит {age:.0f} с — дольше {BMU_MAX_AGE:.0f} с)"
        out.append(Finding(5, f"ТРК {nz.pump} пист. {nz.number}: на колонке доза/налив (состояние {info.state}), а "
                              f"заказа в программе нет{why}", {"pump": nz.pump, "nozzle": nz.number,
                                                              "emu_state": info.state, "status": nz.status.state.value,
                                                              "bmu_age_s": age}))
    return out


def stop_all_findings(h, st) -> list[Finding]:
    """Правило 6: после завершения «Стоп все» все посты заблокированы и ни один рукав имитатора не наливает. Рукава
    без связи (оборваны или уже так видны программе) и отключённые посты остановить нельзя — по ним «Стоп все» честно
    отвечает ошибкой, их не считаем."""
    out: list[Finding] = []
    free = [p for p in st.pumps() if p not in st.blocked]
    if free:
        out.append(Finding(6, f"После «Стоп все» не заблокированы посты: {free}", {"pumps": free}))
    for nz in st.nozzles:
        if h.is_cut(nz) or nz.pump in st.disabled or nz.status.state == State.OFFLINE:
            continue
        if emu_info(nz).fueling:
            out.append(Finding(6, f"После «Стоп все» ТРК {nz.pump} пист. {nz.number} продолжает наливать",
                               {"pump": nz.pump, "nozzle": nz.number}))
    return out


def check_stop_all(h) -> list[Finding]:
    """Правило 6 — находки, сделанные в момент окончания «Стоп все» (перехват в стенде)."""
    return h.take_events(6)


def busy_pumps(station, receipts=None) -> list[int]:
    """Посты с активной операцией по спецификации: есть заказ, идёт налив или остановленный налив без заказа,
    чек за налив ждёт выбора ЧЕК / БЕЗ ЧЕКА или печатается (receipts — `FuelReceipts` рабочего места)."""
    waiting = {r["pump"] for r in receipts.unprinted() if r["state"] in ("choice", "pending")} if receipts else set()
    out = []
    for pump in station.pumps():
        nzs = [n for n in station.nozzles if n.pump == pump]
        if pump in waiting or any(n.order is not None or n.status.state in (State.FUELING, State.STOPPED)
                                  for n in nzs):
            out.append(pump)
    return out


def exit_findings(busy: list[int], left: bool) -> list[Finding]:
    """Правило 7: «Выход» при активных операциях не закрывает окно, без них — закрывает (busy — посты с операциями
    до нажатия, left — вышли ли в меню)."""
    if busy and left:
        return [Finding(7, f"«Выход» закрыл рабочее место при активных операциях (посты {busy})", {"busy": busy})]
    if not busy and not left:
        return [Finding(7, "«Выход» не закрыл рабочее место, хотя активных операций нет", {})]
    return []


def check_exit(h) -> list[Finding]:
    """Правило 7 — находки нажатий «Выход» (действие проверяет каждое)."""
    return h.take_events(7)


def start_must_refuse(h, st, pump: int) -> str:
    """Правило 9: «Старт» поста «требует проверки» должен отказать, пока нет связи или доза на колонке. Возвращает
    причину обязательного отказа (пусто — отказывать не обязан); доза — по имитатору, а не по кэшу программы."""
    if pump not in st.needs_check:
        return ""
    for nz in st.nozzles:
        if nz.pump != pump:
            continue
        if h.is_cut(nz) or nz.status.state == State.OFFLINE or not nz.line.connected:
            return "нет связи с колонкой"
        if emu_info(nz).armed:
            return "доза на колонке"
    return ""


def start_findings(pump: int, why: str, refused: bool) -> list[Finding]:
    if why and not refused:
        return [Finding(9, f"ТРК {pump}: «Старт» принят на посту «требует проверки», хотя {why}",
                        {"pump": pump, "reason": why})]
    return []


def check_needs_check(h) -> list[Finding]:
    """Правило 9: пост «требует проверки» заблокирован, не принимает заказы (заказа на нём нет) и в журнале есть запись
    аварийного сброса с пометкой; отказ «Старт» проверяется в момент нажатия (перехват в стенде)."""
    out = h.take_events(9)
    st = h.station
    for pump in sorted(st.needs_check):
        with h.journal.lock:
            marked = h.journal.db.execute("SELECT COUNT(*) FROM fills WHERE pump = ? AND counter_check = ?",
                                          (pump, EMERGENCY_CHECK)).fetchone()[0]
        if not marked:
            out.append(Finding(9, f"ТРК {pump} «требует проверки», а записи аварийного сброса с пометкой в журнале нет",
                               {"pump": pump}))
        if pump not in st.blocked:
            out.append(Finding(9, f"ТРК {pump} «требует проверки», но не заблокирована", {"pump": pump}))
        for nz in st.nozzles:
            if nz.pump == pump and nz.order is not None:
                out.append(Finding(9, f"ТРК {pump} «требует проверки» и приняла заказ ({nz.order.kind.value} "
                                      f"{nz.order.value})", {"pump": pump, "nozzle": nz.number}))
    return out


def check_window(h) -> list[Finding]:
    """Правило 8: минимальный размер рабочего места ≤ 1280×1024, кнопки операций не за пределами окна."""
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtWidgets import QPushButton
    ws = h.ws
    if ws is None or not ws.isVisible():
        return []
    out: list[Finding] = []
    hint, fixed = ws.minimumSizeHint(), ws.minimumSize()
    w, hh = max(hint.width(), fixed.width()), max(hint.height(), fixed.height())
    if w > MAX_W or hh > MAX_H:
        out.append(Finding(8, f"Минимальный размер рабочего места {w}×{hh} больше {MAX_W}×{MAX_H}",
                           {"min_size": [w, hh], "large": h.large}))
    area = ws.rect()
    for b in ws.panel.findChildren(QPushButton) + [ws.btn_exit]:      # кнопки операций; плитки резервуаров — не они
        if not b.isVisibleTo(ws):
            continue
        r = QRect(b.mapTo(ws, QPoint(0, 0)), b.size())
        if not area.contains(r):
            out.append(Finding(8, f"Кнопка «{b.text()}» за пределами окна: {r.x()},{r.y()} {r.width()}×{r.height()}"
                                  f" при окне {area.width()}×{area.height()}",
                               {"button": b.text(), "rect": [r.x(), r.y(), r.width(), r.height()],
                                "window": [area.width(), area.height()]}))
    return out


# порядок фиксирован: он входит в воспроизводимость (какая находка первая)
def check_receipts(h) -> list[Finding]:
    """Правило 10 — касса: у каждого налива по основанию с чеком есть запись о чеке (напечатан, ждёт выбора,
    не напечатан или закрыт без чека — но не потерян); номера ФД напечатанных чеков не повторяются."""
    ws = h.ws
    fr = ws.receipts if ws is not None else None
    if fr is None:
        return []
    rows = fr.journal.since("")
    have = {r["fill_id"] for r in rows}
    out = []
    for f in h.journal.recent(1_000_000):
        if (f["payment"] and fr.basis_needs_receipt(f["payment"]) and f["id"] not in have
                and _dec(f["amount"]) not in (None, Decimal(0))):
            out.append(Finding(10, f"Налив без записи о чеке: ТРК {f['pump']}, {f['amount']} ₽, {f['payment']}",
                               {"fill_id": f["id"], "pump": f["pump"]}))
    seen: dict = {}
    for r in rows:
        if r["state"] == "printed" and r["fd"] is not None:
            if r["fd"] in seen:
                out.append(Finding(10, f"Номер ФД {r['fd']} у двух чеков", {"receipts": [seen[r["fd"]], r["id"]]}))
            seen.setdefault(r["fd"], r["id"])
    return out


# ====================== правило 11: смена ======================

def _pair(nz) -> tuple[int, int]:
    return (nz.pump, nz.number)


def taint(h, nz, reason: str) -> None:
    """Пистолет, у которого счётчик и программа законно расходятся (доза с пульта, обрыв во время налива, литры
    аварийного сброса «от себя», «требует проверки»): исключение сверки правила 11(в) для открытой смены и для
    смен, открытых, пока причина не прошла (`refresh_taint`)."""
    pair = _pair(nz)
    h.taint[pair] = reason
    cur = h.menu.shift.current() if getattr(h, "menu", None) is not None else None
    if cur is not None:
        h.shift_dirty.setdefault(cur.id, {}).setdefault(pair, reason)


def taint_open_shift(h, shift_id: int) -> None:
    """Смена открылась: действующие исключения переходят и на неё (доза с пульта могла начаться до открытия)."""
    dirty = h.shift_dirty.setdefault(shift_id, {})
    for pair, reason in list(h.taint.items()):
        dirty.setdefault(pair, reason)


def refresh_taint(h) -> None:
    """Пост «требует проверки» — исключение для всех его пистолетов; исключение снимается, когда пистолет свободен:
    колонка ничего не ждёт, заказа нет, связь есть, пост не «требует проверки», доза с пульта кончилась."""
    st = h.station
    for nz in st.nozzles:
        if nz.pump in st.needs_check:
            taint(h, nz, "требует проверки")
    cur = h.menu.shift.current()
    by_pair = {_pair(n): n for n in st.nozzles}
    for pair, reason in list(h.taint.items()):
        if cur is not None:
            h.shift_dirty.setdefault(cur.id, {}).setdefault(pair, reason)
        nz = by_pair.get(pair)
        if nz is None:
            del h.taint[pair]
            continue
        busy = (nz.order is not None or nz.pump in st.needs_check or h.is_cut(nz) or not emu_info(nz).quiet
                or key_of(nz) in h.bmu_nozzles or nz.status.state in (State.FUELING, State.STOPPED))
        if not busy:
            del h.taint[pair]


def check_shift(h) -> list[Finding]:
    """Правило 11 — смена: (а) пока смена закрыта, ни один новый заказ не отправлен в линию; (б) у каждой закрытой
    смены есть `report_path` и файл отчёта; (в) сверка «счётчик ↔ программа» каждой закрытой смены без `bad`, кроме
    пистолетов с исключением (`taint`, аварийная запись в наливах смены), пистолетов без данных и смен, посреди
    которых пересобиралась станция («Параметры → Сохранить»: имитаторы и суммарники начинаются заново). Каждая
    закрытая смена проверяется один раз."""
    from pathlib import Path

    from ..reports.shift_report import shift_report
    from ..shift.journal import fills_of
    from ..stationcfg import runtime
    out = h.take_events(11)
    svc = h.menu.shift
    refresh_taint(h)
    if svc.current() is None:
        known = h.orders_at_close
        for nz in h.station.nozzles:
            if sent_order(nz) and not any(nz.order is o for o in known):
                known.append(nz.order)                      # одна находка на заказ
                out.append(Finding(11, f"ТРК {nz.pump} пист. {nz.number}: смена закрыта, а заказ "
                                       f"({nz.order.kind.value} {nz.order.value}) отправлен в линию",
                                   {"pump": nz.pump, "nozzle": nz.number, "kind": nz.order.kind.value,
                                    "value": str(nz.order.value)}))
    for s in svc.sj.all():
        if s.is_open or s.id in h.shift_checked:
            continue
        h.shift_checked.add(s.id)
        if not s.report_path or not Path(s.report_path).exists():
            out.append(Finding(11, f"Смена № {s.number} закрыта, а сменного отчёта нет (путь «{s.report_path}»)",
                               {"shift": s.number, "report_path": s.report_path}))
        if s.id in h.shift_rebuilt:
            h.shift_rows["смен без сверки"] += 1
            continue
        now = svc.clock_now()
        rep = shift_report(svc.sj, h.journal, runtime(h.menu.config), s, now)
        fills = fills_of(h.journal, s, now.isoformat(timespec="seconds"))
        emergency = {(int(f["pump"]), int(f["nozzle"])) for f in fills          # литры ввёл оператор
                     if f["counter_check"] in (EMERGENCY_CHECK, AFTER_EMERGENCY_CHECK)}
        dirty = h.shift_dirty.get(s.id, {})
        for row in rep.counters:
            pair = (int(row.pump), int(row.nozzle))
            if row.start is None or row.end is None or pair in dirty or pair in emergency:
                h.shift_rows["исключено"] += 1
                continue
            h.shift_rows["сверено"] += 1
            if not row.bad:
                continue
            out.append(Finding(11, f"Смена № {s.number}: ТРК {row.pump} пист. {row.nozzle} — {row.verdict} "
                                   f"(по счётчику {row.by_counter} л, по программе {row.by_program} л)",
                               {"shift": s.number, "pump": row.pump, "nozzle": row.nozzle, "start": str(row.start),
                                "end": str(row.end), "by_program": str(row.by_program), "diff": str(row.diff)}))
    return out


ALL_RULES = [check_exceptions, check_fuel, check_money, check_invisible_order, check_dose_without_order,
             check_stop_all, check_exit, check_needs_check, check_window, check_receipts, check_shift]


def check_all(h) -> list[Finding]:
    out: list[Finding] = []
    for rule in ALL_RULES:
        out += rule(h)
    return out
