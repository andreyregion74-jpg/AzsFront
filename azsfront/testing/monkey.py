"""Цикл «обезьяны»: случайное действие -> прогон часов -> проверка правил. Отчёт при находке и командная строка.

    python -m azsfront.testing.monkey --seed 1 --steps 2000 --runs 10 --config demo|pde|multi|livny|all
        [--profile chaos|realistic|mixed] [--large] [--dark] [--no-shrink] [--shrink-seconds N]

Весь выбор — из одного `random.Random(seed)`: одинаковый seed даёт одинаковые шаги и итог."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt

from . import actions as actions_mod
from .harness import CONFIGS, STEP, Harness, WAIT_LIMIT, Watchdog
from .rules import Finding, check_all

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "monkey"          # отчёты; в git не попадают (см. .gitignore)
STEP_LIMIT = 300.0                          # реальных секунд на один шаг (сценарная продажа — до минуты); дольше — зависание
ADVANCE_QUARTERS = (1, 20)                  # прогон часов на каждом шаге: 0,25 … 5 с


@dataclass
class Report:
    config: str
    seed: int
    large: bool = False
    dark: bool = False
    steps: list[dict] = field(default_factory=list)         # журнал шагов: что, с какими параметрами, на сколько секунд
    counts: dict[str, int] = field(default_factory=dict)    # действие -> сколько раз выполнено
    findings: list[Finding] = field(default_factory=list)
    digest: str = ""                                        # итог прогона для сравнения воспроизводимости
    snapshot: dict = field(default_factory=dict)            # состояние на конец прогона (на находке — в отчёт)
    report_path: str | None = None
    png_path: str | None = None
    hung: bool = False                                      # зависание: операции окна или главный поток
    seconds: float = 0.0                                    # реальное время прогона (только для вывода)
    profile: str = ""
    stats: dict = field(default_factory=dict)               # строки журнала по видам (см. journal_stats)
    minimal: list[dict] = field(default_factory=list)       # сокращённый сценарий (CLI, по находке)
    stub_path: str | None = None
    shrink_note: str = ""                                   # «не воспроизводится повтором» / «остановлено по лимиту»
    timed_out: bool = False                                 # повтор остановлен по сроку (`replay(deadline=)`)

    @property
    def steps_done(self) -> int:
        """Шаги прогона; последняя запись «конец смены» (settle) — не шаг."""
        return sum(1 for s in self.steps if s["action"] != SETTLE)

    def as_dict(self) -> dict:
        return {"config": self.config, "seed": self.seed, "large": self.large, "dark": self.dark,
                "profile": self.profile, "steps_done": self.steps_done, "steps": self.steps, "counts": self.counts,
                "stats": self.stats, "findings": [f.as_dict() for f in self.findings],
                "minimal_steps": self.minimal, "test_stub": self.stub_path, "shrink_note": self.shrink_note, "snapshot": self.snapshot}


def choose(h: Harness, actions: list):
    """Действие по весам среди тех, что сейчас имеют смысл; None — делать нечего."""
    avail = [a for a in actions if a.can(h)]
    if not avail:
        return None
    return h.rng.choices(avail, weights=[a.weight for a in avail])[0]


def journal_stats(h: Harness) -> dict:
    """Что набралось в журнале за прогон: сколько строк и каких (чтобы знать, что правила денег и топлива работали)."""
    with h.journal.lock:
        rows = h.journal.db.execute("SELECT preset_kind, preset_value, volume, amount, prepaid, accepted, payment,"
                                    " counter_check FROM fills").fetchall()
    st = {"rows": len(rows), "литры": 0, "рубли": 0, "полный бак": 0, "наличные с «Принято»": 0, "недолив": 0,
          "аварийные": 0, "после аварийного": 0, "техотпуск": 0}
    tech = {b.name for b in h.ws.bases if b.tech} if h.ws is not None else set()
    for kind, value, volume, amount, prepaid, accepted, payment, check in rows:
        if kind in st:
            st[kind] += 1
        st["наличные с «Принято»"] += bool(accepted)
        st["техотпуск"] += payment in tech
        st["аварийные"] += check.startswith("аварийный")
        st["после аварийного"] += check.startswith("после аварийного")
        try:
            if kind == "литры" and Decimal(volume) < Decimal(value) - Decimal("0.01"):
                st["недолив"] += 1
            elif kind == "рубли" and prepaid and Decimal(amount) < Decimal(prepaid) - Decimal("0.5"):
                st["недолив"] += 1
        except ArithmeticError:
            pass
    closed = [x for x in h.menu.shift.sj.all() if not x.is_open]
    st["смен закрыто"] = len(closed)
    st["с отчётом"] = sum(bool(x.report_path) and Path(x.report_path).exists() for x in closed)
    st.update({f"пистолетов {k}" if k != "смен без сверки" else k: v for k, v in h.shift_rows.items()})
    return st


def do_step(h: Harness, act, draws: list | None, seconds: float) -> tuple[str, list]:
    """Выполнить действие и прогнать часы. `draws` — числа выбора из записи шага (повтор) или None (запись).
    Возвращает (описание, числа выбора)."""
    h.rng.begin(draws)
    detail = ""
    try:
        detail = act.run(h, h.rng) or ""
    except Exception as e:  # noqa: BLE001 — исключение в самом действии — тоже находка правила 1
        detail = f"исключение: {e.__class__.__name__}"
        h.add_error(Finding(1, f"Исключение в действии «{act.name}»: {e.__class__.__name__}: {e}",
                            {"traceback": traceback.format_exc()}))
    h.wait_idle()
    h.advance(seconds)
    return detail, list(h.rng.log)


def step_once(h: Harness, actions: list, n: int) -> dict:
    """Один шаг: действие, затем прогон часов; возвращает запись шага — данные для повтора (действие, числа выбора,
    секунды) и пояснения для человека (detail, answers)."""
    before = len(h.answers)
    if h.watchdog is not None:
        h.watchdog.arm(f"шаг {n}")
    act = choose(h, actions)
    seconds = h.rng.randint(*ADVANCE_QUARTERS) * STEP
    if act is None:
        name, detail, draws, seconds = "-", "нет доступных действий", [], 0.25
        h.advance(seconds)
    else:
        name = act.name
        detail, draws = do_step(h, act, None, seconds)
    if h.watchdog is not None:
        h.watchdog.disarm()
    return {"n": n, "action": name, "detail": detail, "advance": seconds, "draws": draws,
            "answers": h.answers[before:]}


SETTLE = "__конец смены__"          # последний «шаг» прогона: закрытие смены (settle), тоже записан как данные


def settle(h: Harness) -> None:
    """Конец прогона, как закрывает смену оператор: окна закрыты, связь восстановлена, краны повешены, налив и доза
    с пульта кончились, заказы сняты кнопкой «Отменить заказ», чеки — «Без чека» / «Закрыть без чека», и смена
    закрыта из главного меню (движение наличных верное, Z — ДА; смены на кассе нет — без Z). Тогда правило 2 сверяет суммарники окончательно,
    а правило 11 — закрытую смену. Всё через окно и без своего rng, кроме случайных ответов «Да»/«Нет» (они из rng
    стенда: прогон воспроизводим). Модальных окон после него не остаётся."""
    _settle_posts(h)
    _settle_receipts(h)
    _settle_shift(h)


def _settle_posts(h: Harness) -> None:
    press, click = actions_mod.press, actions_mod.click
    if actions_mod.on_menu(h):
        actions_mod.click_menu(h, "Управление")
    for _ in range(6):
        if actions_mod.modal(h) is None and not h.ws.overlay.isVisible() and not h.ws.panel.more_open:
            break
        press(h, Qt.Key_Escape)
    h.restore_all()
    emu = actions_mod._emul(h)                      # отказ кассы, отложенный «касса: отказ», — как связь с колонками
    if emu is not None:
        emu.fail_next(None)
        emu.fail_mode(None)
    for nz in h.station.nozzles:
        if nz.line.emulator.nozzles[nz.addr].nozzle_up:
            nz.line.emulator.hang(nz.addr)
    h.advance(10.0)
    for _ in range(3):
        for pump in h.station.pumps():
            if any(n.pump == pump and (n.order is not None or n.status.state.value == "остановлена")
                   for n in h.station.nozzles):
                press(h, Qt.Key_0 + pump)
                click(h, h.ws.panel.btn_cancel_order)
                if actions_mod.modal(h) is not None:        # «Аварийный сброс»: связь вернулась — закрыть окно
                    press(h, Qt.Key_Escape)
        h.advance(2.0)


def _settle_receipts(h: Harness) -> None:
    """Чеки, мешающие закрыть смену: ждущий выбора — «Без чека» на посту, не напечатанный — «Закрыть без чека»
    в окне «Касса»."""
    from ..kassa.journal import ReceiptJournal
    ws = h.ws
    if ws is None or ws.receipts is None:
        return
    for pump in h.station.pumps():
        if ws.receipts.waiting(pump) is not None:
            actions_mod.press(h, Qt.Key_0 + pump)
            actions_mod.click(h, ws.panel.btn_no_receipt)
    if ReceiptJournal(h.journal).unfinished() and actions_mod.open_tile_page(h, "Чеки"):
        page = actions_mod._kassa_page(h)
        if page is not None:
            h.shift_plan = {"kassa_yes": True}              # «Закрыть без чека?» — «Да»
            try:
                page.update_view()
                for rid in page.row_ids():
                    page.select(rid)
                    if actions_mod.usable(page.btn_skip):
                        actions_mod.click(h, page.btn_skip)
                        page.update_view()
            finally:
                h.shift_plan = {}
        actions_mod.press(h, Qt.Key_Escape)
    for _ in range(4):
        if actions_mod.modal(h) is None and not ws.overlay.isVisible() and not ws.panel.more_open:
            break
        actions_mod.press(h, Qt.Key_Escape)




def _settle_shift(h: Harness) -> None:
    """Закрыть смену из главного меню, Z — ДА (смены на кассе нет — окно само закрывает без Z). Не закрылась
    (в том числе Z не снялся) — находка правила 11 с текстами окна «Смена»."""
    from ..ui.workstation import EMERGENCY_SECONDS
    if h.ws is not None and h.ws.emergency_posts():      # «аварийный сброс — верните клиенту» держит закрытие минуту
        h.advance(EMERGENCY_SECONDS + 1.0)
    texts: list[str] = []
    if h.menu.shift.is_open and not h.hung:
        texts.append(actions_mod._shift_do(h, {"z": "yes", "cash_ok": True, "open": True}, "btn_close"))
    if h.menu.shift.is_open and not h.hung:
        h.add_event([Finding(11, "Конец прогона: смена не закрылась — " + " | ".join(t for t in texts if t),
                             {"texts": texts})])


def run_monkey(config: str = "demo", seed: int = 0, steps: int = 100, large: bool = False, dark: bool = False,
               actions: list | None = None, out_dir: str | Path | None = ...,
               wait_limit: float = WAIT_LIMIT, step_limit: float = STEP_LIMIT, on_hang=None,
               forward_stderr: bool = True, final: bool = True, profile: str = "mixed") -> Report:
    """Прогон до первой находки или `steps` шагов. Отчёт JSON + PNG пишется в `out_dir` (None — не писать),
    только если есть находка. `step_limit` — реальных секунд на шаг: дольше — находка «зависание» от сторожа
    главного потока; `on_hang(h, finding)` — что делать сторожу (по умолчанию: отчёт и `os._exit(3)`, потому что
    зависший главный поток иначе не остановить). `final` — после шагов без находок «закрыть смену» (`settle`) и
    проверить все правила ещё раз (это тоже шаг записи). `profile` — веса действий: chaos | realistic | mixed
    (`actions`, если задан, главнее)."""
    out_dir = OUT_DIR if out_dir is ... else out_dir
    actions = actions_mod.profile_actions(profile) if actions is None else actions
    report = Report(config, seed, large, dark, profile=profile)
    t0 = time.perf_counter()
    h = Harness(config, seed, large=large, dark=dark)
    h.report_ref = report
    h.forward_stderr(forward_stderr)
    try:
        h.wait_limit = wait_limit
        hang = on_hang or (lambda hh, finding: _exit_on_hang(hh, finding, out_dir))
        h.watchdog = Watchdog(step_limit, lambda finding: _main_hang(h, report, finding, hang))
        h.watchdog.start()
        counts: Counter = Counter()
        for n in range(1, steps + 1):
            rec = step_once(h, actions, n)
            report.steps.append(rec)
            counts[rec["action"]] += 1
            report.findings = check_all(h)
            if h.hung:
                report.hung = True
            if report.findings:
                break
        if final and not report.findings and not h.hung:
            if h.watchdog is not None:
                h.watchdog.arm("конец прогона")
            h.rng.begin()
            settle(h)
            report.steps.append({"n": len(report.steps) + 1, "action": SETTLE, "detail": "", "advance": 0.0,
                                 "draws": list(h.rng.log), "answers": []})
            report.findings = check_all(h)
            if h.watchdog is not None:
                h.watchdog.disarm()
        report.counts = dict(counts)
        report.stats = journal_stats(h)
        report.digest = h.digest()
        report.snapshot = h.snapshot()
        if report.findings and out_dir is not None:
            report.report_path, report.png_path = write_report(report, h, Path(out_dir))
    finally:
        if h.watchdog is not None:
            h.watchdog.stop()
        report.hung = report.hung or h.hung
        h.close()
        report.seconds = time.perf_counter() - t0
    return report


def replay(config: str, steps: list[dict], seed: int = 0, large: bool = False, dark: bool = False,
           actions: list | None = None, wait_limit: float = WAIT_LIMIT, deadline: float | None = None) -> Report:
    """Повтор сценария по списку записанных шагов — без генератора случайных чисел: действие берётся по имени,
    выбор — из `draws`, секунды — из `advance`. Шаг, действие которого сейчас невозможно (после сокращения
    сценария состояние другое) или неизвестно, пропускается. Останавливается на первой находке; конец смены
    (`SETTLE`) выполняется как шаг. `deadline` — срок по `time.monotonic()`: между шагами повтор останавливается
    (`Report.timed_out`), чтобы сокращение длинного сценария укладывалось в отведённое время."""
    by_name = {a.name: a for a in (actions_mod.ALL_ACTIONS if actions is None else actions)}
    report = Report(config, seed, large, dark)
    h = Harness(config, seed, large=large, dark=dark)
    h.report_ref = report
    h.forward_stderr(False)
    try:
        h.wait_limit = wait_limit
        for n, rec in enumerate(steps, 1):
            if deadline is not None and time.monotonic() > deadline:
                report.timed_out = True
                break
            name = rec["action"]
            done = {"n": n, "action": "-", "detail": "пропущен", "advance": 0.0, "draws": [], "answers": []}
            if name == SETTLE:
                h.rng.begin(rec.get("draws", []))
                settle(h)
                done.update(action=SETTLE, detail="", draws=rec.get("draws", []))
            else:
                act = by_name.get(name)
                if act is not None and act.can(h):
                    detail, _ = do_step(h, act, rec.get("draws", []), float(rec["advance"]))
                    done.update(action=name, detail=detail, advance=float(rec["advance"]),
                                draws=rec.get("draws", []))
            report.steps.append(done)
            report.findings = check_all(h)
            if h.hung:
                report.hung = True
            if report.findings:
                break
        report.digest = h.digest()
        report.stats = journal_stats(h)
    finally:
        report.hung = report.hung or h.hung
        h.close()
    return report


def _main_hang(h: Harness, report: Report, finding: Finding, hang) -> None:
    """Сторож заметил зависание главного потока (вызывается из потока сторожа)."""
    h.add_error(finding)
    report.hung = True
    hang(h, finding)


def _exit_on_hang(h: Harness, finding: Finding, out_dir=...) -> None:
    """По умолчанию: главный поток завис насовсем — отчёт со всем, что известно, и выход из процесса."""
    r = h.report_ref
    r.findings = [*r.findings, finding]
    try:
        r.snapshot = h.snapshot()
    except Exception:  # noqa: BLE001 — состояние могло быть в середине изменения
        pass
    out_dir = OUT_DIR if out_dir is ... else out_dir
    path = write_report(r, h, Path(out_dir), png=False)[0] if out_dir is not None else "(не записан)"
    print(f"ЗАВИСАНИЕ: {finding.text}\n{finding.details['traceback']}\nотчёт: {path}", file=sys.stderr, flush=True)
    _hard_exit(3)


def _hard_exit(code: int) -> None:
    """Выйти немедленно, не ожидая потоков: зависшие операции окна не дают обычному выходу завершиться."""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def write_report(report: Report, h: Harness, out_dir: Path, png: bool = True) -> tuple[str, str | None]:
    """data/monkey/<конфиг>-<seed>-<время>.json и .png (снимок окна на момент находки)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f"{report.config}-{report.seed}-{datetime.now():%Y%m%d_%H%M%S}"
    path, k = out_dir / f"{base}.json", 1
    while path.exists():
        k += 1
        path = out_dir / f"{base}-{k}.json"
    path.write_text(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    img = path.with_suffix(".png")
    return str(path), (str(img) if png and h.grab(img) else None)


def summary(r: Report) -> str:
    top = ", ".join(f"{k} {v}" for k, v in sorted(r.counts.items(), key=lambda kv: -kv[1]))
    head = f"{r.config} seed={r.seed} профиль={r.profile} шагов={r.steps_done} находок={len(r.findings)} ({r.seconds:.1f} с)"
    lines = [head, f"  действия: {top}"]
    if r.stats:
        lines.append("  журнал: " + ", ".join(f"{k} {v}" for k, v in r.stats.items()))
    for f in r.findings:
        lines.append(f"  ПРАВИЛО {f.rule}: {f.text}")
    if r.report_path:
        lines.append(f"  отчёт: {r.report_path}")
    if r.minimal:
        lines.append(f"  сценарий: {len(r.minimal)} шаг(ов); заготовка теста: {r.stub_path}")
    if r.shrink_note:
        lines.append(f"  {r.shrink_note}")
    return "\n".join(lines)


def shrink_report(r: Report, seconds: float | None = None) -> None:
    """Сократить сценарий найденного нарушения (в пределах числа повторов и времени), положить шаги в отчёт и
    заготовку теста рядом с ним. Находка, которую повтор по шагам не воспроизводит, заготовки не получает —
    только пометка «не воспроизводится повтором» (в отчёте и на консоли)."""
    from . import shrink as shrink_mod
    f = next((x for x in r.findings if x.rule != 1 or "ависание" not in x.text), None)
    if f is None or r.hung or not r.report_path:
        return
    key = shrink_mod.finding_key(f)
    res = shrink_mod.shrink_ex(r.steps, key, r.config, seed=r.seed, large=r.large, dark=r.dark,
                               seconds=shrink_mod.SHRINK_SECONDS if seconds is None else seconds)
    r.shrink_note = res.note
    data = json.loads(Path(r.report_path).read_text(encoding="utf-8"))
    data["shrink_note"] = r.shrink_note
    if res.status != "not_reproduced":
        r.minimal = res.steps
        stub = shrink_mod.make_test(r.config, r.minimal, f.rule, seed=r.seed, large=r.large, dark=r.dark,
                                    text=f.text, note=res.note, key=key)
        stub_path = Path(r.report_path).with_name(Path(r.report_path).stem + "-test.py")
        stub_path.write_text(stub, encoding="utf-8")
        r.stub_path = str(stub_path)
    data["minimal_steps"], data["test_stub"] = r.minimal, r.stub_path
    Path(r.report_path).write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def write_last(reports: list[Report], argv_text: str, out_dir: Path | None = None) -> Path:
    """data/monkey/last.txt: итог последнего запуска — прогоны, частоты действий, строки журнала, находки и шаги."""
    out_dir = Path(out_dir or OUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    total: Counter = Counter()
    rows: Counter = Counter()
    for r in reports:
        total.update(r.counts)
        rows.update(r.stats)
    lines = [f"Запуск: {argv_text}", f"Время: {datetime.now():%Y-%m-%d %H:%M:%S}", "",
             f"Прогонов: {len(reports)}, шагов: {sum(r.steps_done for r in reports)}, "
             f"с находками: {sum(bool(r.findings) for r in reports)}", "", "Прогоны:"]
    lines += [summary(r) for r in reports]
    lines += ["", "Журнал (всего): " + ", ".join(f"{k} {v}" for k, v in rows.items()), "",
              "Действия (всего, по убыванию):"]
    lines += [f"  {v:6d}  {k}" for k, v in total.most_common()]
    lines += ["", "Находки:"]
    found = False
    for r in reports:
        for f in r.findings:
            found = True
            lines.append(f"  {r.config} seed={r.seed} шаг {r.steps_done} правило {f.rule}: {f.text}")
        if r.shrink_note:
            lines.append(f"    {r.shrink_note}")
        if r.minimal:
            lines.append(f"    сценарий ({len(r.minimal)}):")
            lines += [f"      {i}. {m['action']} {m.get('detail', '')}".rstrip() for i, m in enumerate(r.minimal, 1)]
    if not found:
        lines.append("  нет")
    path = out_dir / "last.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m azsfront.testing.monkey", description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=1, help="первый seed; следующие прогоны — seed+1, seed+2 …")
    ap.add_argument("--steps", type=int, default=2000)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--config", default="demo", choices=[*CONFIGS, "all"])
    ap.add_argument("--profile", default="mixed", choices=actions_mod.PROFILES,
                    help="chaos — случайные нажатия; realistic — в основном целые продажи; mixed — то и другое")
    ap.add_argument("--large", action="store_true", help="крупный шрифт")
    ap.add_argument("--dark", action="store_true", help="тёмная тема")
    ap.add_argument("--no-shrink", action="store_true", help="не сокращать сценарий найденного нарушения")
    ap.add_argument("--shrink-seconds", type=float, default=None,
                    help="предел времени на сокращение одной находки, с (по умолчанию 180)")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):         # консоль cp1251 не знает «₽» и т. п. — вывод не должен падать
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    names = list(CONFIGS) if args.config == "all" else [args.config]
    reports, hung = [], False
    for name in names:
        for i in range(args.runs):
            r = run_monkey(name, args.seed + i, args.steps, args.large, args.dark, profile=args.profile)
            if r.findings and not args.no_shrink:
                shrink_report(r, args.shrink_seconds)
            print(summary(r), flush=True)
            if r.stub_path:
                print(Path(r.stub_path).read_text(encoding="utf-8"), flush=True)
            reports.append(r)
            hung = hung or r.hung
    bad = sum(bool(r.findings) for r in reports)
    last = write_last(reports, " ".join(sys.argv[1:]) if argv is None else " ".join(argv))
    print(f"\nвсего шагов {sum(r.steps_done for r in reports)}, прогонов с находками: {bad}; итог: {last}", flush=True)
    if hung:                                    # зависшие потоки операций не дадут процессу выйти сами
        _hard_exit(1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
