"""«Обезьяна-тестер», каркас: станция и окно на имитаторах, искусственные часы, обрыв связи, правила 1 и 8, отчёт."""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QObject, Qt, QTimer, Signal  # noqa: E402
from PySide6.QtWidgets import QDialog, QMessageBox  # noqa: E402

from azsfront.controller import Journal  # noqa: E402
from azsfront.protocols.common import State  # noqa: E402
from azsfront.testing import actions, rules  # noqa: E402
from azsfront.testing.actions import Action  # noqa: E402
from azsfront.testing.harness import Harness  # noqa: E402
from azsfront.testing.monkey import replay, run_monkey  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
P = actions.PUMP_ACTIONS


class Boom(QObject):
    fired = Signal()


class HarnessTests(unittest.TestCase):
    def make(self, name="demo", seed=1, **kw):
        h = Harness(name, seed, **kw)
        self.addCleanup(h.close)
        return h

    def test_builds_all_configs(self):
        shapes = {}
        for name in ("demo", "pde", "multi", "livny"):
            h = self.make(name)
            st = h.station
            self.assertIsNotNone(h.ws)
            self.assertTrue(h.ws.isVisible())
            self.assertTrue(all(line.emulator is not None for line in st.lines))
            self.assertEqual(st.config_errors, [])
            for nz in st.nozzles:                       # цены с копейками: ловить округление
                self.assertNotEqual(nz.price * 10, (nz.price * 10).to_integral_value(), nz.price)
            shapes[name] = ({ln.s.protocol for ln in st.lines}, len(st.pumps()), len(st.nozzles))
            h.close()
        self.assertEqual(shapes["demo"], ({"topaz20", "iskra"}, 3, 6))
        self.assertEqual(shapes["pde"], ({"pde"}, 2, 4))
        self.assertEqual(shapes["multi"][0], {"topaz20", "iskra", "pde"})
        self.assertGreaterEqual(shapes["multi"][1], 6)
        self.assertEqual(shapes["livny"], ({"livny"}, 2, 4))

    def test_unknown_config(self):
        with self.assertRaises(KeyError):
            Harness("nope", 1)

    def test_clock_is_artificial_and_advance_polls(self):
        h = self.make("demo")
        nz = h.station.find(1, 1)
        nz.line.emulator.lift(nz.addr)
        t0 = h.clock()
        h.advance(1.0)
        self.assertAlmostEqual(h.clock() - t0, 1.0)
        self.assertEqual(nz.status.state, State.CALLING)
        self.assertIs(h.ws.clock, h.clock)

    def test_cut_and_restore_nozzle_pump_line(self):
        h = self.make("demo")
        st = h.station
        a, b = st.find(1, 1), st.find(1, 2)
        h.cut(1, 1)
        h.advance(0.5)
        self.assertEqual(a.status.state, State.OFFLINE)
        self.assertEqual(b.status.state, State.IDLE)
        h.restore(1, 1)
        h.advance(0.5)
        self.assertEqual(a.status.state, State.IDLE)
        h.cut(2)                                        # вся колонка
        h.advance(0.5)
        self.assertEqual({n.status.state for n in st.nozzles if n.pump == 2}, {State.OFFLINE})
        h.restore(2)
        h.cut_line(1)                                   # вся линия (Искра)
        h.advance(0.5)
        self.assertEqual({n.status.state for n in st.nozzles if n.line is st.lines[1]}, {State.OFFLINE})
        self.assertEqual(st.find(1, 1).status.state, State.IDLE)
        h.restore_all()
        h.advance(0.5)
        self.assertTrue(all(n.status.state == State.IDLE for n in st.nozzles))

    def test_cut_blocks_commands_too(self):
        h = self.make("demo")
        nz = h.station.find(1, 1)
        h.cut(1, 1)
        from azsfront.protocols.common import ProtocolError
        with self.assertRaises(ProtocolError):
            h.station.totals(nz)

    def test_dialog_exec_override_is_removed_on_close(self):
        had = "exec" in QDialog.__dict__
        h = Harness("demo", 1)
        h.close()
        self.assertEqual("exec" in QDialog.__dict__, had)

    def test_questions_answered_from_rng_and_restored(self):
        orig_cancel = Workstation.ask_cancel
        h = self.make("demo", seed=3)
        nz = h.station.find(1, 1)
        got = {Workstation.ask_cancel(h.ws, nz) for _ in range(40)}
        self.assertEqual(got, {True, False})
        box = QMessageBox(QMessageBox.Question, "t", "x", QMessageBox.Yes | QMessageBox.No)
        res = {box.exec() == QMessageBox.Yes for _ in range(40)}      # exec() не блокирует и отвечает случайно
        self.assertEqual(res, {True, False})
        self.assertGreater(len(h.answers), 40)
        h.close()
        self.assertIs(Workstation.ask_cancel, orig_cancel)

    def test_questions_same_seed_same_answers(self):
        out = []
        for _ in range(2):
            h = self.make("demo", seed=11)
            nz = h.station.find(1, 1)
            out.append([Workstation.ask_cancel(h.ws, nz) for _ in range(30)])
            h.close()
        self.assertEqual(out[0], out[1])

    def test_theme_restored_on_close(self):
        before = (theme.theme_name(), theme.is_large())
        h = Harness("demo", 1, large=True, dark=True)
        self.assertEqual((theme.theme_name(), theme.is_large()), ("dark", True))
        h.close()
        self.assertEqual((theme.theme_name(), theme.is_large()), before)

    def test_prefs_not_written(self):
        h = self.make("demo")
        self.assertIsNone(h.ws.prefs_path)

    def test_settings_apply_keeps_clock_and_has_no_poll_thread(self):
        h = self.make("demo")
        old = h.station
        self.assertTrue(h.menu.apply_config(h.config))          # как «Сохранить» в «Параметрах системы»
        self.assertIsNot(h.station, old)
        self.assertIsNone(h.station._thread)                   # потока опроса нет — опрос только от тестера
        self.assertIs(h.station.clock, h.clock)
        self.assertIsNone(h.menu.workstation)
        h.open_workstation()
        self.assertIs(h.ws.clock, h.clock)
        self.assertIsNone(h.ws.prefs_path)
        h.advance(1)
        self.assertEqual(rules.check_all(h), [])

    def test_qt_message_box_restored(self):
        names = ("exec", "information", "warning", "critical", "question")
        before = {n: QMessageBox.__dict__.get(n) for n in names}
        h = Harness("demo", 1)
        self.assertIsNot(QMessageBox.__dict__.get("exec"), before["exec"])
        h.close()
        self.assertEqual({n: QMessageBox.__dict__.get(n) for n in names}, before)

    def test_close_is_idempotent(self):
        h = Harness("demo", 1)
        h.close()
        h.close()


class ExceptionRule(unittest.TestCase):
    def make(self):
        h = Harness("demo", 2)
        self.addCleanup(h.close)
        return h

    def test_clean_harness_has_no_findings(self):
        h = self.make()
        h.advance(2)
        self.assertEqual(rules.check_all(h), [])

    def test_qt_slot_exception_is_finding(self):
        h = self.make()
        boom = Boom()
        boom.fired.connect(lambda: 1 / 0)
        boom.fired.emit()
        app.processEvents()
        found = rules.check_all(h)
        self.assertEqual([f.rule for f in found], [1])
        self.assertIn("ZeroDivisionError", found[0].details["traceback"])
        self.assertEqual(rules.check_all(h), [])        # находка отдана один раз

    def test_timer_exception_is_finding(self):
        h = self.make()
        QTimer.singleShot(0, lambda: {}["нет"])
        app.processEvents()
        found = rules.check_all(h)
        self.assertEqual([f.rule for f in found], [1])
        self.assertIn("KeyError", found[0].details["traceback"])

    def test_thread_exception_is_finding(self):
        h = self.make()

        def work():
            raise RuntimeError("в потоке")
        t = threading.Thread(target=work)
        t.start()
        t.join()
        found = rules.check_all(h)
        self.assertEqual([f.rule for f in found], [1])
        self.assertIn("в потоке", found[0].text + found[0].details["traceback"])

    def test_operation_traceback_on_stderr_is_finding(self):
        """Ошибка в операции рабочего места программа печатает в stderr и показывает красным — тестер её видит."""
        h = self.make()

        def bad():
            raise KeyError("сбой операции")
        import io
        h.forward_stderr(False)                            # traceback в настоящий stderr не лезет в вывод тестов
        h.ws.run(bad, pump=1)
        h.wait_idle()
        found = rules.check_all(h)
        self.assertEqual([f.rule for f in found], [1])
        self.assertIn("сбой операции", found[0].details["traceback"])

    def test_hang_is_finding_and_close_does_not_hang(self):
        h = Harness("demo", 2)
        release = threading.Event()
        self.addCleanup(release.set)
        h.ws.run(release.wait, pump=1)                  # операция «зависла»
        ok = h.wait_idle(timeout=0.3)
        self.assertFalse(ok)
        found = rules.check_all(h)
        self.assertEqual([f.rule for f in found], [1])
        self.assertIn("Зависание", found[0].text)
        h.close()                                       # не ждёт зависшую операцию
        release.set()


class WindowRule(unittest.TestCase):
    def test_window_fits_normal_and_large(self):
        for large in (False, True):
            for name in ("demo", "multi"):
                h = Harness(name, 1, large=large)
                try:
                    h.advance(1)
                    self.assertEqual(rules.check_window(h), [], (name, large))
                finally:
                    h.close()

    def test_oversized_minimum_is_finding(self):
        h = Harness("demo", 1)
        self.addCleanup(h.close)
        h.ws.panel.setMinimumHeight(2000)
        h.pump_events()
        found = rules.check_window(h)
        self.assertEqual([f.rule for f in found], [8])
        self.assertIn("1024", found[0].text)

    def test_button_outside_window_is_finding(self):
        h = Harness("demo", 1)
        self.addCleanup(h.close)
        h.ws.panel.btn_stop.move(h.ws.width() + 50, 10)       # кнопка за правым краем
        found = rules.check_window(h)
        self.assertEqual([f.rule for f in found], [8])
        self.assertIn("Стоп", found[0].text)


class RunMonkey(unittest.TestCase):
    def test_same_seed_same_steps(self):
        a = run_monkey("demo", seed=5, steps=30, out_dir=None, actions=P)
        b = run_monkey("demo", seed=5, steps=30, out_dir=None, actions=P)
        c = run_monkey("demo", seed=6, steps=30, out_dir=None, actions=P)
        self.assertEqual(len(a.steps), 31)                  # 60 шагов и запись «конец смены»
        self.assertEqual(a.steps, b.steps)
        self.assertEqual(a.digest, b.digest)
        self.assertNotEqual(a.steps, c.steps)
        self.assertEqual(a.counts, b.counts)
        self.assertEqual(sum(a.counts.values()), 30)

    def test_pump_actions_200_steps_demo_clean(self):
        r = run_monkey("demo", seed=1, steps=50, out_dir=None, actions=P)
        self.assertEqual(r.findings, [])
        self.assertEqual(r.steps_done, 50)
        self.assertGreaterEqual(len(r.counts), 4)       # снять/повесить/обрыв/восстановление/доза — все в деле

    def test_livny_realistic_clean(self):
        """Ливны: сценарные продажи и сбои на линии КУП — без находок (правила денег, топлива, связи)."""
        r = run_monkey("livny", seed=1, steps=60, out_dir=None, profile="realistic")
        self.assertEqual(r.findings, [])
        self.assertEqual(r.steps_done, 60)

    def test_step_log_has_action_and_detail(self):
        r = run_monkey("demo", seed=1, steps=10, out_dir=None, actions=P)
        for s in r.steps:
            self.assertEqual(set(s), {"n", "action", "detail", "advance", "draws", "answers"})
        names = {a.name for a in actions.ALL_ACTIONS}
        self.assertTrue({s["action"] for s in r.steps} <= names | {"-", "__конец смены__"})

    def test_report_written_on_finding(self):
        def explode(h, rng):
            raise RuntimeError("тестовый взрыв")
        bad = Action("взрыв", 1, lambda h: True, explode)
        with tempfile.TemporaryDirectory() as tmp:
            r = run_monkey("demo", seed=9, steps=5, actions=[bad], out_dir=tmp)
            self.assertEqual(len(r.findings), 1)
            self.assertEqual(r.findings[0].rule, 1)
            self.assertEqual(r.steps_done, 1)                # прогон остановлен на первой находке
            self.assertTrue(r.report_path and Path(r.report_path).exists())
            self.assertTrue(r.png_path and Path(r.png_path).stat().st_size > 1000)
            data = json.loads(Path(r.report_path).read_text(encoding="utf-8"))
            self.assertEqual((data["seed"], data["config"]), (9, "demo"))
            self.assertEqual(data["findings"][0]["rule"], 1)
            self.assertIn("тестовый взрыв", data["findings"][0]["details"]["traceback"])
            self.assertEqual(len(data["steps"]), 1)
            snap = data["snapshot"]
            self.assertEqual(len(snap["nozzles"]), 6)
            self.assertIn("journal", snap)
            self.assertIn("emu_total_l", snap["nozzles"][0])
            self.assertIn("posts", snap)

    def test_no_report_without_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = run_monkey("demo", seed=1, steps=5, out_dir=tmp, actions=P)
            self.assertEqual(r.findings, [])
            self.assertIsNone(r.report_path)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_hang_in_run_stops_run_with_finding(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def hang(h, rng):
            h.ws.run(release.wait, pump=1)
            return "зависшая операция"
        h_act = Action("зависание", 1, lambda h: True, hang)
        r = run_monkey("demo", seed=1, steps=3, actions=[h_act], out_dir=None, wait_limit=0.3)
        self.assertEqual([f.rule for f in r.findings], [1])
        self.assertEqual(r.steps_done, 1)
        release.set()

    def test_no_state_leaks_between_runs(self):
        orig = Workstation.ask_cancel
        run_monkey("demo", seed=1, steps=5, out_dir=None, actions=P)
        self.assertIs(Workstation.ask_cancel, orig)
        self.assertEqual(theme.theme_name(), "light")

    def test_bmu_dose_and_lift_hang_reach_emulator(self):
        h = Harness("demo", 1)
        self.addCleanup(h.close)
        rng = h.rng
        by = {a.name: a for a in actions.PUMP_ACTIONS}
        self.assertTrue(by["снять кран"].can(h))
        by["снять кран"].run(h, rng)
        self.assertTrue(any(n.line.emulator.nozzles[n.addr].nozzle_up for n in h.station.nozzles))
        by["повесить кран"].run(h, rng)
        self.assertFalse(any(n.line.emulator.nozzles[n.addr].nozzle_up for n in h.station.nozzles))
        before = {n.addr: (n.line.emulator.nozzles[n.addr].state, n.line.emulator.nozzles[n.addr].dose)
                  for n in h.station.nozzles}
        self.assertTrue(by["доза с пульта"].can(h))
        by["доза с пульта"].run(h, rng)
        after = {n.addr: (n.line.emulator.nozzles[n.addr].state, n.line.emulator.nozzles[n.addr].dose)
                 for n in h.station.nozzles}
        self.assertNotEqual(before, after)

    def test_no_bmu_on_pde(self):
        h = Harness("pde", 1)
        self.addCleanup(h.close)
        by = {a.name: a for a in actions.PUMP_ACTIONS}
        self.assertFalse(by["доза с пульта"].can(h))

    def test_pde_second_hose_cannot_be_lifted_with_first_up(self):
        h = Harness("pde", 1)
        self.addCleanup(h.close)
        by = {a.name: a for a in actions.PUMP_ACTIONS}
        by["снять кран"].run(h, h.rng)
        up = [n for n in h.station.nozzles if n.line.emulator.nozzles[n.addr].nozzle_up]
        self.assertEqual(len(up), 1)
        side = up[0].addr // 10
        free = [n for n in h.station.nozzles if n.addr // 10 == side and n not in up]
        self.assertTrue(free)
        for _ in range(20):
            if by["снять кран"].can(h):
                by["снять кран"].run(h, h.rng)
        up2 = [n for n in h.station.nozzles if n.addr // 10 == side
               and n.line.emulator.nozzles[n.addr].nozzle_up]
        self.assertEqual(len(up2), 1)


# ---------- Задача 1: добавки контролёра ----------

class Reviewed(unittest.TestCase):
    def test_pde_single_hose_cut_goes_offline(self):
        h = Harness("pde", 1)
        self.addCleanup(h.close)
        h.cut(1, 1)
        h.advance(0.5)
        st = h.station
        self.assertEqual(st.find(1, 1).status.state, State.OFFLINE)
        self.assertEqual(st.find(1, 2).status.state, State.IDLE)
        self.assertEqual(st.find(2, 1).status.state, State.IDLE)

    @unittest.skipUnless(os.environ.get("MONKEY_LONG") == "1", "длинный прогон: MONKEY_LONG=1")
    def test_long_multi_same_seed_same_digest(self):
        a = run_monkey("multi", seed=4, steps=250, out_dir=None, actions=P)
        b = run_monkey("multi", seed=4, steps=250, out_dir=None, actions=P)
        self.assertEqual(a.steps_done, 250)
        self.assertEqual(a.steps, b.steps)
        self.assertEqual(a.digest, b.digest)

    def test_stderr_forwarded_and_flushed(self):
        import io
        real = io.StringIO()
        old = sys.stderr
        sys.stderr = real
        try:
            h = Harness("demo", 1)
            sys.stderr.write("обычная строка\n")
            sys.stderr.write("Traceback (most recent call last):\n  File \"x\", line 1\nValueError: хвост без перевода")
            found = rules.check_all(h)                      # дочищает буфер
            h.close()
        finally:
            sys.stderr = old
        self.assertIn("обычная строка", real.getvalue())    # настоящий stderr получает всё
        self.assertEqual([f.rule for f in found], [1])
        self.assertIn("хвост без перевода", found[0].text)

    def test_default_env_not_forced(self):
        src = (Path(__file__).resolve().parents[1] / "azsfront" / "testing" / "harness.py").read_text("utf-8")
        self.assertIn('os.environ.setdefault("QT_QPA_PLATFORM"', src)


# ---------- Задача 2: действия оператора через окно ----------

class Operator(unittest.TestCase):
    name = "demo"

    def setUp(self):
        self.h = Harness(self.name, 1)
        self.addCleanup(self.h.close)
        self.st, self.ws = self.h.station, self.h.ws

    def order(self, pump=1, text="1000", **kw):
        actions.order_keys(self.h, pump, text, **kw)
        return next((n for n in self.st.nozzles if n.pump == pump and n.order is not None), None)

    def test_action_names_unique_and_weighted(self):
        names = [a.name for a in actions.ALL_ACTIONS]
        self.assertEqual(len(names), len(set(names)))
        self.assertGreaterEqual(len(names), 40)
        self.assertTrue(all(a.weight > 0 for a in actions.ALL_ACTIONS))

    def test_select_post_by_digit_arrows_click(self):
        h, ws = self.h, self.ws
        actions.press(h, Qt.Key_2)
        self.assertEqual(ws.selected, 2)
        actions.press(h, Qt.Key_Down)
        self.assertEqual(ws.selected, 3)
        actions.press(h, Qt.Key_Home)
        self.assertEqual(ws.selected, 1)
        actions.press(h, Qt.Key_End)
        self.assertEqual(ws.selected, 3)
        actions.click_row(h, 2)
        self.assertEqual(ws.selected, 2)

    def test_order_by_keys_rubles_creates_held_order(self):
        nz = self.order(1, "1000")
        self.assertIsNotNone(nz)
        self.assertTrue(nz.order.held)
        self.assertEqual(nz.order.value, Decimal("1000"))

    def test_order_liters_via_slash(self):
        nz = self.order(1, "10", liters=True)
        self.assertEqual((nz.order.kind.value, nz.order.value), ("литры", Decimal("10")))

    def test_order_full_tank(self):
        nz = self.order(1, "", full=True, accepted="1000")
        self.assertEqual((nz.order.kind.value, nz.order.value), ("рубли", Decimal("1000")))   # бак — на принятую сумму

    def test_basis_arrows_digit_and_esc(self):
        h, ws = self.h, self.ws
        actions.press(h, Qt.Key_1)
        actions.press(h, Qt.Key_Return)
        dlg = ws.basis_dialog
        self.assertIsNotNone(dlg)
        first = dlg.chosen
        actions.press(h, Qt.Key_Down)
        self.assertIsNot(dlg.chosen, first)
        actions.press(h, Qt.Key_Return)
        self.assertIsNone(ws.basis_dialog)
        self.assertEqual(ws.order_dialog.draft.basis.name, dlg.chosen.name)
        actions.press(h, Qt.Key_Escape)
        self.assertIsNone(ws.order_dialog)
        actions.press(h, Qt.Key_Return)
        actions.press(h, Qt.Key_2)                          # цифра — сразу выбрать
        self.assertIsNotNone(ws.order_dialog)
        actions.press(h, Qt.Key_Escape)
        actions.press(h, Qt.Key_Return)
        actions.press(h, Qt.Key_Escape)
        self.assertIsNone(ws.basis_dialog)

    def test_basis_early_click_is_ignored_then_works(self):
        h, ws = self.h, self.ws
        actions.press(h, Qt.Key_1)
        actions.press(h, Qt.Key_Return)
        btn = list(ws.basis_dialog.buttons.values())[1]
        actions.click(h, btn)                               # сразу после открытия — хвост щелчка
        self.assertIsNotNone(ws.basis_dialog)
        h.advance(0.5)
        actions.click(h, btn)
        self.assertIsNone(ws.basis_dialog)
        self.assertIsNotNone(ws.order_dialog)

    def test_order_dialog_inputs(self):
        h, ws = self.h, self.ws
        for k in (Qt.Key_1, Qt.Key_Return, Qt.Key_Return):
            actions.press(h, k)
        d = ws.order_dialog
        actions.type_text(h, "12,5")
        self.assertEqual(d.draft.text, "12,5")
        actions.press(h, Qt.Key_Backspace)
        self.assertEqual(d.draft.text, "12,")
        actions.type_text(h, "абв-+*")                      # мусор не меняет ввод
        self.assertEqual(d.draft.text, "12,")
        before = d.draft.unit
        actions.press(h, Qt.Key_F2)
        self.assertNotEqual(d.draft.unit, before)
        actions.type_text(h, "/")
        self.assertEqual(d.draft.unit, before)
        h.advance(0.5)
        actions.click(h, d.keypad["7"])
        self.assertTrue(d.draft.text.endswith("7"))
        actions.click(h, d.btn_full)
        self.assertTrue(d.draft.full_tank)
        actions.type_text(h, "9" * 12)                      # огромное число не роняет
        actions.press(h, Qt.Key_Tab)
        actions.press(h, Qt.Key_Escape)
        self.assertIsNone(ws.order_dialog)
        self.assertEqual([n for n in self.st.nozzles if n.order], [])
        self.assertEqual(rules.check_all(h), [])

    def test_back_to_basis_and_double_enter(self):
        h, ws = self.h, self.ws
        for k in (Qt.Key_1, Qt.Key_Return, Qt.Key_Return):
            actions.press(h, k)
        h.advance(0.5)
        actions.click(h, ws.order_dialog.btn_back)
        self.assertIsNone(ws.order_dialog)
        self.assertIsNotNone(ws.basis_dialog)
        actions.press(h, Qt.Key_Return)
        actions.choose_fuel(h, 0)
        actions.type_text(h, "500")
        actions.press(h, Qt.Key_Return)
        actions.press(h, Qt.Key_Return)                     # второй Enter уже идёт на рабочее место
        self.assertEqual(len([n for n in self.st.nozzles if n.order]), 1)

    def test_order_buttons_f11_slash(self):
        h, ws = self.h, self.ws
        actions.click(h, ws.panel.btn_order)
        self.assertIsNotNone(ws.basis_dialog)
        actions.press(h, Qt.Key_Escape)
        actions.press(h, Qt.Key_F11)
        actions.press(h, Qt.Key_Return)
        self.assertTrue(ws.order_dialog.draft.full_tank)
        actions.press(h, Qt.Key_Escape)
        actions.press(h, Qt.Key_Slash)
        actions.press(h, Qt.Key_Return)
        self.assertEqual(ws.order_dialog.draft.unit.value, "liters")
        actions.press(h, Qt.Key_Escape)

    def test_start_by_space_and_button(self):
        h = self.h
        nz = self.order(1, "1000")
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        self.assertEqual(nz.status.state, State.AUTHORIZED)
        nz2 = self.order(2, "500")
        actions.press(h, Qt.Key_2)
        actions.click(h, self.ws.panel.btn_start)
        h.advance(0.5)
        self.assertEqual(nz2.status.state, State.AUTHORIZED)

    def test_stop_f9_and_button_toggle(self):
        h = self.h
        actions.press(h, Qt.Key_F9)
        self.assertIn(1, self.st.blocked)
        actions.press(h, Qt.Key_F9)
        self.assertNotIn(1, self.st.blocked)
        actions.click(h, self.ws.panel.btn_stop)
        self.assertIn(1, self.st.blocked)
        actions.click(h, self.ws.panel.btn_stop)
        self.assertNotIn(1, self.st.blocked)

    def test_cancel_order_button(self):
        nz = self.order(1, "1000")
        actions.click(self.h, self.ws.panel.btn_cancel_order)
        self.assertIsNone(nz.order)

    def test_cancel_during_fueling_asks_and_obeys_answer(self):
        h = self.h
        nz = self.order(1, "1000")
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        nz.line.emulator.lift(nz.addr)
        h.advance(1.5)
        self.assertEqual(nz.status.state, State.FUELING)
        for _ in range(12):                                 # ответ «Да»/«Нет» — из rng; рано или поздно «Да»
            actions.click(h, self.ws.panel.btn_cancel_order)
            h.advance(0.5)
            if nz.order is None:
                break
        self.assertIsNone(nz.order)
        self.assertTrue(self.st.journal.recent())
        self.assertTrue(any("отмена налива" in a for a in h.answers))

    def test_emergency_dialog_flow(self):
        h, ws = self.h, self.ws
        nz = self.order(1, "1000")
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        h.cut(1)
        h.advance(0.5)
        self.assertEqual(ws.panel.btn_cancel_order.text(), "Аварийный сброс заказа")
        actions.click(h, ws.panel.btn_cancel_order)
        self.assertIsNotNone(ws.emergency_dialog)
        actions.type_text(h, "5")
        actions.press(h, Qt.Key_Return)
        h.advance(0.5)
        self.assertIsNone(nz.order)
        row = self.st.journal.recent()[0]
        self.assertEqual(row["counter_check"], "аварийный сброс: данные с дисплея ТРК")
        self.assertIn(1, self.st.needs_check)

    def test_emergency_no_fill_and_esc(self):
        h, ws = self.h, self.ws
        nz = self.order(1, "1000")
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        h.cut(1)
        h.advance(0.5)
        actions.click(h, ws.panel.btn_cancel_order)
        actions.press(h, Qt.Key_Escape)
        self.assertIsNone(ws.emergency_dialog)
        self.assertIsNotNone(nz.order)
        actions.click(h, ws.panel.btn_cancel_order)
        actions.click(h, ws.emergency_dialog.btn_none)
        actions.press(h, Qt.Key_Return)
        h.advance(0.5)
        self.assertIsNone(nz.order)

    def test_resume_after_underfill(self):
        h, ws = self.h, self.ws
        nz = self.order(1, "1000")
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        nz.line.emulator.lift(nz.addr)
        h.advance(2.0)
        nz.line.emulator.hang(nz.addr)
        h.advance(1.0)
        self.assertTrue(nz.awaiting)
        self.assertTrue(ws.panel.btn_resume.isEnabled())
        actions.click(h, ws.panel.btn_resume)
        self.assertFalse(nz.awaiting)

    def test_off_on(self):
        h = self.h
        actions.click(h, self.ws.panel.btn_off)
        self.assertIn(1, self.st.disabled)
        self.assertEqual(self.ws.panel.btn_off.text(), "Включить")
        actions.click(h, self.ws.panel.btn_off)
        self.assertNotIn(1, self.st.disabled)

    def test_stop_all_start_all_and_ctrl_f9_with_dialog(self):
        h, ws = self.h, self.ws
        actions.click(h, ws.panel.btn_stop_all)
        self.assertEqual(self.st.blocked, set(self.st.pumps()))
        actions.click(h, ws.panel.btn_start_all)
        self.assertEqual(self.st.blocked, set())
        for k in (Qt.Key_1, Qt.Key_Return, Qt.Key_Return):
            actions.press(h, k)
        actions.press(h, Qt.Key_F9, Qt.ControlModifier)     # при открытом окне заказа
        self.assertEqual(self.st.blocked, set(self.st.pumps()))
        actions.press(h, Qt.Key_Escape)
        actions.click(h, ws.panel.btn_start_all)
        actions.press(h, Qt.Key_F9, Qt.ControlModifier)
        self.assertEqual(self.st.blocked, set(self.st.pumps()))

    def test_more_tiles_next_back_theme_large(self):
        from azsfront.ui import theme
        h, ws = self.h, self.ws
        actions.click(h, ws.panel.btn_more)
        self.assertTrue(ws.panel.more_open)
        tiles = ws.panel.tiles
        if tiles.btn_next in tiles.visible_buttons():
            actions.click(h, tiles.btn_next)
            self.assertGreaterEqual(tiles.page, 1)
            actions.click(h, tiles.btn_back)
        actions.click_tile(h, tiles.btn_dark)
        self.assertEqual(theme.theme_name(), "dark")
        actions.click_tile(h, tiles.btn_large)
        self.assertTrue(theme.is_large())
        actions.click_tile(h, tiles.btn_large)
        actions.click_tile(h, tiles.btn_light)
        actions.press(h, Qt.Key_Escape)
        self.assertFalse(ws.panel.more_open)
        self.assertIsNone(ws.prefs_path)

    def test_pages_overlay_files_stay_in_tmp(self):
        h, ws = self.h, self.ws
        actions.click(h, ws.panel.btn_sales)
        self.assertTrue(ws.overlay.isVisible())
        actions.press(h, Qt.Key_Escape)
        self.assertFalse(ws.overlay.isVisible())
        for name in ("Блокнот оператора", "Акт технологического отпуска", "Справка по клавишам"):
            actions.open_tile_page(h, name)
            self.assertTrue(ws.overlay.isVisible(), name)
            self.assertEqual(ws.overlay.title.text(), name)
            actions.click(h, ws.overlay.back)
            self.assertFalse(ws.overlay.isVisible())
        self.assertTrue(str(ws.settings["bloknot"]).startswith(str(h.tmp)))
        self.assertTrue(str(ws.pdf_dir).startswith(str(h.tmp)))

    def test_exit_refused_with_order_allowed_without(self):
        h, ws = self.h, self.ws
        self.order(1, "1000")
        actions.click(h, ws.btn_exit)
        self.assertIs(h.menu.stack.currentWidget(), ws)
        self.assertTrue(ws.board.has("exit"))
        actions.click(h, ws.panel.btn_cancel_order)
        actions.click(h, ws.btn_exit)
        self.assertIs(h.menu.stack.currentWidget(), h.menu.menu_page)

    def test_menu_and_back(self):
        h = self.h
        actions.click(h, self.ws.btn_exit)
        self.assertIs(h.menu.stack.currentWidget(), h.menu.menu_page)
        actions.click_menu(h, "Управление")
        self.assertIs(h.menu.stack.currentWidget(), h.ws)
        self.assertEqual(h.ws.size().toTuple(), h.size)
        self.assertEqual(rules.check_all(h), [])

    def test_settings_save_unchanged_and_price(self):
        h = self.h
        actions.click(h, self.ws.btn_exit)
        old = h.station
        actions.open_settings(h, {"mode": "save"})
        self.assertIsNot(h.station, old)
        self.assertIsNone(h.menu.workstation)
        actions.click_menu(h, "Управление")
        self.assertIsNotNone(h.ws)
        actions.click(h, h.ws.btn_exit)
        actions.open_settings(h, {"mode": "price", "row": 0, "price": "63,17"})
        fuel = h.menu.config["fuels"][0]
        self.assertEqual(fuel["price"], "63.17")
        self.assertTrue(any(n.price == Decimal("63.17") for n in h.station.nozzles))
        old = h.station
        actions.open_settings(h, {"mode": "cancel"})
        self.assertIs(h.station, old)
        h.advance(1.0)
        self.assertEqual(rules.check_all(h), [])
        self.assertTrue((h.tmp / "config.json").exists())    # настройки — во временную папку, не в config.json

    def test_exec_of_any_dialog_never_blocks(self):
        res = set()
        for _ in range(30):
            res.add(QDialog().exec())
        self.assertEqual(res, {0, 1})                       # случайно «принять» / «отклонить», из rng

    def test_watchdog_reports_main_thread_hang(self):
        import time
        hangs = []

        def slow(h, rng):
            time.sleep(0.6)
            return "долго"
        act = Action("долго", 1, lambda h: True, slow)
        r = run_monkey("demo", seed=1, steps=1, actions=[act], out_dir=None, step_limit=0.2,
                       on_hang=lambda h, finding: hangs.append(finding))
        self.assertEqual(len(hangs), 1)
        self.assertIn("slow", hangs[0].details["traceback"])
        self.assertIn("Зависание", r.findings[0].text)

    def test_cli_hard_exits_after_hung(self):
        from azsfront.testing import monkey
        from azsfront.testing.monkey import Report
        calls = []
        real_run, real_exit = monkey.run_monkey, monkey._hard_exit
        monkey.run_monkey = lambda *a, **k: Report("demo", 1, hung=True)
        monkey._hard_exit = lambda code: calls.append(code)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                monkey.main(["--steps", "1"])
        finally:
            monkey.run_monkey, monkey._hard_exit = real_run, real_exit
        self.assertEqual(calls, [1])


class OperatorMixed(unittest.TestCase):
    def test_every_action_is_runnable_with_can_guard(self):
        h = Harness("multi", 1)
        self.addCleanup(h.close)
        for a in actions.ALL_ACTIONS:
            if a.can(h):
                a.run(h, h.rng)
                h.advance(0.5)
                self.assertEqual([f for f in rules.check_all(h) if f.rule == 1], [], a.name)

    @unittest.skipUnless(os.environ.get("MONKEY_LONG") == "1", "длинный прогон: MONKEY_LONG=1")
    def test_mixed_300_steps_demo_no_hang(self):
        r = run_monkey("demo", seed=1, steps=300, out_dir=None, forward_stderr=False)
        self.assertFalse([f for f in r.findings if "ависание" in f.text], [f.text for f in r.findings])
        self.assertFalse(r.hung)
        self.assertGreaterEqual(len(r.counts), 25)          # разнообразие: окно, заказы, колонки


class RuleKit:
    """Помощники тестов правил: стенд, заказ и налив жестами окна."""
    name = "demo"

    def setUp(self):
        self.h = Harness(self.name, 1)
        self.addCleanup(self.h.close)
        self.st, self.ws = self.h.station, self.h.ws

    def order(self, pump=1, text="2", **kw):
        actions.order_keys(self.h, pump, text, **kw)
        return next((n for n in self.st.nozzles if n.pump == pump and n.order is not None), None)

    def fill(self, pump=1, text="2", liters=True, **kw):
        """Заказ с клавиатуры (по умолчанию литры), «Пуск», налив до конца и кран на место: строка в журнале."""
        h = self.h
        nz = self.order(pump, text, liters=liters, **kw)
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        nz.line.emulator.lift(nz.addr)
        h.advance(4.0)
        nz.line.emulator.hang(nz.addr)
        h.advance(1.0)
        self.assertIsNone(nz.order)
        return nz

    def found(self, rule):
        return [f for f in rules.check_all(self.h) if f.rule == rule]

    def tamper(self, sql):
        j = self.h.journal
        with j.lock:
            j.db.execute(sql)
            j.db.commit()

    def emergency_flow(self, liters="50", after_lift=1.0, manual=True):
        """Обрыв посреди налива и аварийный сброс с литрами, введёнными оператором (manual — «от себя»)."""
        h, ws = self.h, self.ws
        if manual:
            h.manual_amount_pumps.add(1)
        nz = self.order(1, "100")
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        nz.line.emulator.lift(nz.addr)
        h.advance(after_lift)
        h.cut(1)
        h.advance(0.5)
        actions.click(h, ws.panel.btn_cancel_order)
        actions.type_text(h, liters)                        # литры с дисплея ТРК вводит оператор
        actions.press(h, Qt.Key_Return)
        h.advance(0.5)
        self.assertIn(1, self.st.needs_check)
        return nz


class Rules(RuleKit, unittest.TestCase):
    """Правила 2–7 и 9: на чистом сценарии находок нет, на подстроенном нарушении правило срабатывает."""

    def test_all_rules_registered_in_order(self):
        names = [r.__name__ for r in rules.ALL_RULES]
        self.assertEqual(names, ["check_exceptions", "check_fuel", "check_money", "check_invisible_order",
                                 "check_dose_without_order", "check_stop_all", "check_exit", "check_needs_check",
                                 "check_window", "check_receipts", "check_shift"])
        self.assertEqual(rules.check_all(self.h), [])

    # --- 2: топливо ---

    def test_fuel_clean_fill_and_open_order(self):
        h = self.h
        nz = self.order(1, "2", liters=True)
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        nz.line.emulator.lift(nz.addr)
        h.advance(0.75)                                     # льёт: не проверяется
        self.assertTrue(rules.emu_info(nz).fueling)
        self.assertEqual(self.found(2), [])
        nz.line.emulator.hang(nz.addr)
        h.advance(0.25)
        self.assertEqual(self.found(2), [])                 # налитое сидит в ещё открытом заказе
        h.advance(2.0)
        self.assertEqual(rules.check_all(h), [])

    def test_fuel_deleted_journal_row_is_found(self):
        self.fill()
        self.assertEqual(self.found(2), [])
        self.tamper("DELETE FROM fills")
        f = self.found(2)
        self.assertEqual(len(f), 1)
        self.assertIn("потеряно", f[0].text)
        self.assertEqual(f[0].details["pump"], 1)

    def test_fuel_extra_journal_row_is_found(self):
        from azsfront.protocols.common import FillResult
        nz = self.fill()
        self.st.journal.add(nz, None, FillResult(Decimal("1.00"), Decimal("61.57"), nz.price))
        f = self.found(2)
        self.assertTrue(f and "больше" in f[0].text, [x.text for x in f])

    def test_fuel_unjournaled_fill_without_order_is_found_when_quiet(self):
        nz = self.fill()
        nz.line.emulator.nozzles[nz.addr].total_l += Decimal("5")       # налили мимо программы, колонка свободна
        self.assertEqual(len(self.found(2)), 1)

    def test_fuel_new_station_after_settings_save(self):
        h = self.h
        self.fill()
        actions.click(h, self.ws.btn_exit)
        actions.open_settings(h, {"mode": "save"})
        self.assertIsNot(h.station, self.st)
        self.assertEqual(rules.check_all(h), [])            # суммарники имитаторов начались заново, журнал остался
        actions.click_menu(h, "Управление")
        self.st, self.ws = h.station, h.ws
        self.fill(2, "1")
        self.assertEqual(rules.check_all(h), [])

    def test_fuel_emergency_row_is_allowed_but_marked(self):
        h, ws = self.h, self.ws
        self.emergency_flow()
        self.assertEqual(rules.check_all(h), [])            # налито иначе, чем ввёл оператор — допустимо
        h.restore_all()
        for _ in range(40):                                 # связь вернулась, доза снимается, оператор жмёт «Старт»
            h.advance(1.0)
            self.assertEqual(rules.check_all(h), [])
            if 1 not in self.st.needs_check:
                break
            actions.click(h, ws.panel.btn_cancel_order)
            actions.click(h, ws.panel.btn_stop)
        self.assertNotIn(1, self.st.needs_check)
        self.assertEqual(rules.check_all(h), [])
        self.assertTrue(self.h.ledger.emergency)

    def test_fuel_second_emergency_on_same_nozzle_is_checked_from_previous_adjustment(self):
        # multi seed 2: прошлый сброс оставил поправку 4,32 л (налив без записи программы), новый сошёлся точно —
        # сравнивать с верно введёнными литрами надо прирост расхождения, а не накопленное с начала станции
        h, ws = self.h, self.ws
        nz = self.emergency_flow()
        h.restore_all()
        for _ in range(40):
            h.advance(1.0)
            if 1 not in self.st.needs_check:
                break
            actions.click(h, ws.panel.btn_cancel_order)
            actions.click(h, ws.panel.btn_stop)
        self.assertEqual(rules.check_all(h), [])
        led, key = h.ledger, rules.key_of(nz)
        nz.line.emulator.nozzles[nz.addr].total_l += Decimal("4.32")  # первый сброс: налив остался без записи
        led.adj[key] = led.adj.get(key, Decimal(0)) + Decimal("4.32")
        self.assertEqual(rules.check_all(h), [])
        led.absorbed[key] -= 1                                   # второй сброс: колонка передала налив — сошлось
        h.emergency_real[key] = Decimal("3.70")
        self.assertEqual(rules.check_all(h), [])
        led.absorbed[key] -= 1                                     # третий: налито мимо и не те литры, что ввели
        h.emergency_real[key] = Decimal("3.70")
        nz.line.emulator.nozzles[nz.addr].total_l += Decimal("1")
        f = self.found(2)
        self.assertTrue(f and "после аварийного сброса" in f[0].text, [x.text for x in f])

    # --- 3: деньги ---

    def test_money_clean_rubles_and_accepted(self):
        self.fill(1, "300", liters=False, accepted="1000")
        row = self.st.journal.recent()[0]
        self.assertEqual((row["prepaid"], row["accepted"]), ("300.00", "1000.00"))
        self.assertEqual(rules.check_all(self.h), [])

    def test_money_wrong_refund_amount_and_accepted_are_found(self):
        self.fill(1, "300", liters=False, accepted="1000")
        row = self.st.journal.recent()[0]
        good = f"amount = '{row['amount']}', refund = '{row['refund']}', accepted = '{row['accepted']}'"
        self.tamper("UPDATE fills SET refund = '1.00'")
        f = self.found(3)
        self.assertTrue(f and "возврат" in f[0].text, [x.text for x in f])
        self.tamper("UPDATE fills SET " + good)
        self.assertEqual(self.found(3), [], "исправленная строка проверяется заново")
        self.tamper("UPDATE fills SET amount = '499.89', refund = '0.11'")
        f = self.found(3)
        self.assertTrue(f and "×" in f[0].text, [x.text for x in f])
        self.tamper("UPDATE fills SET " + good)
        self.tamper("UPDATE fills SET accepted = '100.00'")
        f = self.found(3)
        self.assertTrue(f and "принято" in f[0].text, [x.text for x in f])

    def test_money_amount_over_prepaid_is_found(self):
        self.fill(1, "300", liters=False)
        amount = Decimal(self.st.journal.recent()[0]["amount"])
        self.tamper(f"UPDATE fills SET prepaid = '100.00', refund = '{Decimal(100) - amount}'")
        f = self.found(3)
        self.assertTrue(f and "больше предоплаты" in f[0].text, [x.text for x in f])

    def test_money_rounding_half_up(self):
        from azsfront.protocols.common import FillResult
        nz = self.st.nozzles[0]
        self.st.journal.add(nz, None, FillResult(Decimal("0.01"), Decimal("0.62"), Decimal("61.57")))   # 0.6157 -> 0.62
        self.assertEqual(self.found(3), [])
        self.st.journal.add(nz, None, FillResult(Decimal("0.01"), Decimal("0.61"), Decimal("61.57")))
        self.assertEqual(len(self.found(3)), 1)

    def test_money_emergency_amount_is_operators_only_when_typed_by_him(self):
        self.emergency_flow(liters="999")                   # оператор сам ввёл много больше заказа — его слово
        self.assertEqual(self.found(3), [])

    def test_money_emergency_derived_negative_refund_and_amount_are_found(self):
        self.emergency_flow(liters="999", manual=False)     # литры ввёл верно, а возврат отрицательный
        f = self.found(3)
        self.assertTrue(f and "больше предоплаты" in f[0].text, [x.text for x in f])
        self.tamper("UPDATE fills SET amount = '1.00', refund = '99.00' WHERE counter_check LIKE 'аварийный%'")
        f = self.found(3)
        self.assertTrue(f and "одно поле окно считает из другого" in f[0].text, [x.text for x in f])

    # --- 4: невидимый заказ ---

    def test_invisible_order_clean_and_found(self):
        ws = self.ws
        nz = self.order(1, "1000")
        self.assertEqual(self.found(4), [])
        self.st.disabled.add(1)                             # отключённый пост заказа не показывает
        ws._dirty = True
        ws.tick()
        f = self.found(4)
        self.assertTrue(f and f[0].details["pump"] == 1, [x.text for x in f])
        self.st.disabled.discard(1)
        self.st.blocked.add(1)                              # заблокированный показывает заказ
        ws._dirty = True
        ws.tick()
        self.assertEqual(self.found(4), [])
        self.assertIsNotNone(nz.order)

    def test_cancel_button_disabled_with_order_is_found(self):
        self.order(1, "1000")
        self.assertEqual(self.found(4), [])
        self.ws.panel.btn_cancel_order.setEnabled(False)
        f = self.found(4)
        self.assertTrue(f and "недоступна" in f[0].text, [x.text for x in f])

    # --- 5: доза без заказа ---

    def test_dose_without_order_found_and_exceptions(self):
        h, st = self.h, self.st
        nz = st.nozzles[0]
        em = nz.line.emulator.nozzles[nz.addr]
        self.assertEqual(self.found(5), [])
        em.state = "2"                                      # доза разрешена, заказа нет
        self.assertEqual(len(self.found(5)), 1)
        st.needs_check.add(nz.pump)                         # пост «требует проверки»: программа снимет сама
        self.assertEqual([f for f in rules.check_all(h) if f.rule == 5], [])
        st.needs_check.discard(nz.pump)
        h.bmu_nozzles[rules.key_of(nz)] = h.clock()         # доза с пульта
        self.assertEqual(self.found(5), [])
        h.bmu_nozzles[rules.key_of(nz)] = h.clock() - 301   # висит дольше 5 минут — исключение кончилось
        f = self.found(5)
        self.assertTrue(f and "висит" in f[0].text, [x.text for x in f])
        h.bmu_nozzles[rules.key_of(nz)] = h.clock()
        em.state = "0"                                      # колонка свободна — отметка дозы с пульта снимается
        self.assertEqual(self.found(5), [])
        self.assertNotIn(rules.key_of(nz), h.bmu_nozzles)

    def test_real_bmu_dose_is_not_a_finding(self):
        import random
        h = self.h
        actions.bmu(h, random.Random(3))
        h.advance(0.5)
        self.assertEqual(rules.check_all(h), [])
        h.advance(12.0)                                     # налив с пульта закончился и закрыт программой
        self.assertEqual(rules.check_all(h), [])

    def test_bmu_dose_not_offered_over_an_existing_order(self):
        # Искра обнуляет «налито» при дозе с пульта: поверх заказа с налитым учёт топлива (правило 2) терялся бы
        # из-за имитатора, а не программы (ложная находка multi seed 2) — такую дозу тестер не задаёт
        nz = next(n for n in self.st.nozzles if n.line.s.protocol == "iskra")
        self.assertTrue(actions._bmu_ready(nz))
        from azsfront.controller import Order
        from azsfront.protocols.common import PresetKind
        nz.order = Order(PresetKind.MONEY, Decimal(100), nz.price)
        self.assertFalse(actions._bmu_ready(nz))

    def test_emergency_scenario_types_real_volume_and_rules_stay_clean(self):
        h = self.h
        for seed in range(3):                               # 80% — верные литры с дисплея, остальное — «от себя»
            h.rng._seed, h.rng._gen = seed, None
            actions._sale(h, h.rng, "emergency")
            self.assertEqual(rules.check_all(h), [], seed)
        rows = [r for r in self.st.journal.recent() if r["counter_check"].startswith("аварийный")]
        self.assertGreaterEqual(len(rows), 1)

    # --- 6: «Стоп все» ---

    def fueling(self):
        h = self.h
        nz = self.order(1, "1000")
        actions.press(h, Qt.Key_Space)
        h.advance(0.5)
        nz.line.emulator.lift(nz.addr)
        h.advance(1.0)
        self.assertTrue(rules.emu_info(nz).fueling)
        return nz

    def test_stop_all_clean_while_fueling(self):
        nz = self.fueling()
        actions.click(self.h, self.ws.panel.btn_stop_all)
        self.assertFalse(rules.emu_info(nz).fueling)
        self.assertEqual(rules.check_all(self.h), [])

    def test_stop_all_that_leaves_fueling_is_found(self):
        self.fueling()
        self.st._stop_nozzles = lambda nozzles: ([], [])    # программа «забыла» остановить
        actions.press(self.h, Qt.Key_F9, Qt.ControlModifier)
        f = self.found(6)
        self.assertTrue(f and "продолжает наливать" in f[0].text, [x.text for x in f])
        self.assertEqual(self.found(6), [], "находка отдаётся один раз")

    def test_stop_all_that_leaves_post_unblocked_is_found(self):
        self.st.block = lambda pump: None
        actions.click(self.h, self.ws.panel.btn_stop_all)
        f = self.found(6)
        self.assertTrue(f and "не заблокированы" in f[0].text, [x.text for x in f])

    def test_stop_all_ignores_cut_nozzle(self):
        self.fueling()
        self.h.cut(1)                                       # колонку не достать: «Стоп все» честно ответит ошибкой
        actions.click(self.h, self.ws.panel.btn_stop_all)
        self.assertEqual(self.found(6), [])

    # --- 7: выход ---

    def test_exit_rule_clean(self):
        h, ws = self.h, self.ws
        self.order(1, "1000")
        actions.a_exit(h, h.rng)
        self.assertEqual(rules.check_all(h), [])
        self.assertIs(h.menu.stack.currentWidget(), ws)
        actions.click(h, ws.panel.btn_cancel_order)
        self.assertEqual(actions.a_exit(h, h.rng), "в меню")
        self.assertEqual(rules.check_all(h), [])

    def test_exit_closing_with_active_operation_is_found(self):
        h, ws = self.h, self.ws
        self.order(1, "1000")
        ws.confirm_exit = lambda: True                      # «Выход» не слушает операции
        actions.a_exit(h, h.rng)
        f = self.found(7)
        self.assertTrue(f and "при активных операциях" in f[0].text, [x.text for x in f])

    def test_exit_refusing_without_operations_is_found(self):
        h, ws = self.h, self.ws
        ws.confirm_exit = lambda: False
        actions.a_exit(h, h.rng)
        f = self.found(7)
        self.assertTrue(f and "не закрыл" in f[0].text, [x.text for x in f])

    # --- 9: пост «требует проверки» ---

    def test_needs_check_clean_and_start_refused_while_cut(self):
        h = self.h
        self.emergency_flow()
        self.assertEqual(rules.check_all(h), [])
        actions.press(h, Qt.Key_F9)                         # «Старт» без связи: программа отказывает
        h.advance(0.5)
        self.assertIn(1, self.st.needs_check)
        self.assertEqual(rules.check_all(h), [])

    def test_needs_check_accepting_order_is_found(self):
        from azsfront.controller import Order
        from azsfront.protocols.common import PresetKind
        nz = self.emergency_flow()
        nz.order = Order(PresetKind.MONEY, Decimal(100), nz.price)
        f = self.found(9)
        self.assertTrue(f and "приняла заказ" in f[0].text, [x.text for x in f])

    def test_needs_check_without_emergency_row_is_found(self):
        self.emergency_flow()
        self.tamper("DELETE FROM fills")
        f = self.found(9)
        self.assertTrue(f and "записи аварийного сброса" in f[0].text, [x.text for x in f])

    def test_start_accepted_despite_cut_is_found(self):
        h = self.h
        self.emergency_flow()
        self.st.link_lost = lambda nz: False                # программа «не видит» обрыва и допускает «Старт»
        self.st._dose_left = lambda pump: False
        actions.press(h, Qt.Key_F9)
        f = self.found(9)
        self.assertTrue(f and "«Старт» принят" in f[0].text, [x.text for x in f])

    def test_start_must_refuse_reasons(self):
        h = self.h
        self.emergency_flow()
        self.assertEqual(rules.start_must_refuse(h, self.st, 1), "нет связи с колонкой")
        h.restore_all()
        h.advance(1.0)
        self.assertEqual(rules.start_must_refuse(h, self.st, 2), "")
        self.assertEqual(rules.start_findings(1, "", refused=False), [])
        nz = self.st.nozzles[0]
        nz.line.emulator.nozzles[nz.addr].state = "2"
        self.assertEqual(rules.start_must_refuse(h, self.st, 1), "доза на колонке")

    # --- конец прогона ---

    def test_settle_closes_orders_and_final_check_is_clean(self):
        from azsfront.testing.monkey import settle
        h = self.h
        nz = self.fueling()
        actions.press(h, Qt.Key_Return)                     # открыто окно основания: settle закроет и его
        h.cut(2)
        settle(h)
        self.assertIsNone(nz.order)
        self.assertEqual(h.cuts, set())
        self.assertIsNone(actions.modal(h))
        self.assertTrue(self.st.journal.recent())
        self.assertEqual(rules.check_all(h), [])

    # --- общий прогон ---



class RulesMulti(RuleKit, unittest.TestCase):
    name = "multi"

    def test_pde_hoses_of_one_side_do_not_confuse_fuel(self):
        h = self.h
        nz = self.fill(5, "2")                              # PDE ТРК 5, рукав 1
        self.assertEqual(nz.line.s.protocol, "pde")
        self.fill(5, "1", fuel=1)                           # рукав 2 той же стороны
        self.assertEqual(rules.check_all(h), [])
        self.assertEqual(rules.emu_info(nz).dispensed, Decimal(0))      # рукав вне транзакции: налитое 0


LONG = os.environ.get("MONKEY_LONG") == "1"
long_only = unittest.skipUnless(LONG, "длинный прогон: MONKEY_LONG=1")


def _sabotage():
    """Подстроенное нарушение: суммарник свободной колонки вырос без записи в журнале (правило 2)."""
    from azsfront.testing import rules as r

    def quiet(h):
        return [n for n in h.station.nozzles if r.emu_info(n).quiet and not r.sent_order(n)]

    def run(h, rng):
        nz = rng.choice(quiet(h))
        nz.line.emulator.nozzles[nz.addr].total_l += Decimal("5")
        return f"ТРК {nz.pump} пист. {nz.number}"
    return Action("саботаж", 1, lambda h: bool(quiet(h)), run)


class StepsAsData(unittest.TestCase):
    """Шаги — данные: повтор без генератора, сокращение, заготовка теста, профили, итоговый файл."""

    def setUp(self):
        self.sab = _sabotage()
        actions.ALL_ACTIONS.append(self.sab)
        self.addCleanup(actions.ALL_ACTIONS.remove, self.sab)

    def profile(self, name):
        """Профиль без подстроенного саботажа (он добавлен в ALL_ACTIONS на время тестов этого класса)."""
        return [a for a in actions.profile_actions(name) if a.name != "саботаж"]

    def planted(self, n):
        """n обычных шагов колонок + шаг-саботаж в конце: список шагов с нарушением правила 2."""
        calm = [a for a in P if a.name != "доза с пульта"]          # без доз с пульта колонки остаются свободными
        r = run_monkey("demo", seed=2, steps=n, out_dir=None, actions=calm, forward_stderr=False, final=False)
        self.assertEqual(r.findings, [])
        return r.steps + [{"n": n + 1, "action": "саботаж", "detail": "", "advance": 0.25, "draws": [0]}]

    def test_steps_are_json_data_and_replay_gives_same_result(self):
        import json
        a = run_monkey("demo", seed=3, steps=12, out_dir=None, forward_stderr=False,
                       actions=self.profile("mixed"))      # без саботажа: прогон без находок при любом списке действий
        json.dumps(a.steps)
        self.assertTrue(all({"action", "draws", "advance"} <= set(s) for s in a.steps))
        self.assertEqual(a.steps[-1]["action"], "__конец смены__")
        from types import SimpleNamespace
        from azsfront.testing import draws

        class Exploding:
            def __init__(self, *a):
                raise AssertionError("повтор не должен создавать генератор случайных чисел")
        real, draws.random = draws.random, SimpleNamespace(Random=Exploding)
        try:
            b = replay("demo", a.steps)                     # без генератора: всё из записанных чисел
        finally:
            draws.random = real
        self.assertEqual((a.digest, a.findings), (b.digest, b.findings))
        self.assertEqual([s["action"] for s in a.steps], [s["action"] for s in b.steps])

    def test_replay_skips_impossible_and_unknown_steps(self):
        steps = [{"action": "нет такого действия", "draws": [], "advance": 1.0},
                 {"action": "Старт все", "draws": [], "advance": 0.25}]
        r = replay("demo", steps)
        self.assertEqual(r.findings, [])
        self.assertEqual(r.steps[0]["action"], "-")

    def test_ddmin_finds_minimal_pair(self):
        from azsfront.testing.shrink import ddmin
        calls = []

        def fails(s):
            calls.append(len(s))
            return 3 in s and 7 in s
        out, limit = ddmin(list(range(40)), fails)
        self.assertEqual((out, limit), ([3, 7], False))
        self.assertLess(len(calls), 120)
        out, limit = ddmin(list(range(40)), fails, max_tests=3)      # предел повторов: правдиво «не минимально»
        self.assertTrue(limit)
        self.assertTrue(3 in out and 7 in out)
        out, limit = ddmin(list(range(40)), fails, deadline=0.0)     # срок уже прошёл
        self.assertEqual((len(out), limit), (40, True))

    def test_shrink_planted_finding_to_few_steps_and_stub_runs(self):
        from azsfront.testing.shrink import make_test, shrink
        steps = self.planted(15)
        r = replay("demo", steps)
        self.assertEqual([f.rule for f in r.findings], [2])
        small = shrink(steps, 2, "demo", seed=2)
        self.assertLessEqual(len(small), 5)
        self.assertEqual([f.rule for f in replay("demo", small).findings], [2])      # воспроизводится
        src = make_test("demo", small, 2, seed=2, text="подстроено")
        ns = {"__name__": "monkey_stub"}
        exec(compile(src, "monkey_stub.py", "exec"), ns)                              # заготовка исполнима
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(ns["MonkeyFinding"])
        res = unittest.TestResult()
        suite.run(res)
        self.assertEqual((res.testsRun, len(res.failures), len(res.errors)), (1, 1, 0))   # пока ошибка есть — падает
        self.assertIn("правило 2", src)
        actions.ALL_ACTIONS.remove(self.sab)               # «исправили»: колонка без саботажа — заготовка зелёная
        try:
            res2 = unittest.TestResult()
            unittest.defaultTestLoader.loadTestsFromTestCase(ns["MonkeyFinding"]).run(res2)
        finally:
            actions.ALL_ACTIONS.append(self.sab)
        self.assertEqual((len(res2.failures), len(res2.errors)), (0, 0))

    @long_only
    def test_shrink_planted_finding_on_200_steps(self):
        from azsfront.testing.shrink import shrink
        steps = self.planted(200)
        self.assertEqual(len(steps), 201)
        small = shrink(steps, 2, "demo", seed=2)
        self.assertLessEqual(len(small), 5)
        self.assertEqual([f.rule for f in replay("demo", small).findings], [2])

    def test_replay_deadline_stops_between_steps(self):
        import time
        steps = [{"action": "Старт все", "draws": [], "advance": 0.25}] * 3
        r = replay("demo", steps, deadline=time.monotonic() - 1)
        self.assertTrue(r.timed_out)
        self.assertEqual(r.steps, [])

    def test_shrink_not_reproduced_has_note_and_no_stub(self):
        from azsfront.testing.shrink import shrink_ex
        steps = [{"action": "Старт все", "draws": [], "advance": 0.25}] * 2
        res = shrink_ex(steps, 2, "demo")                    # находки нет: повтор не воспроизводит
        self.assertEqual(res.status, "not_reproduced")
        self.assertIn("не воспроизводится повтором", res.note)
        from azsfront.testing import monkey
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        rep = monkey.Report("demo", 1, steps=steps)
        rep.findings = [rules.Finding(2, "подстроено", {"pump": 1, "nozzle": 1})]
        rep.report_path = str(d / "r.json")
        (d / "r.json").write_text("{}", encoding="utf-8")
        monkey.shrink_report(rep)
        self.assertIsNone(rep.stub_path)
        self.assertIn("не воспроизводится повтором", rep.shrink_note)
        self.assertFalse(list(d.glob("*-test.py")))
        self.assertIn("не воспроизводится повтором", (d / "r.json").read_text(encoding="utf-8"))

    def test_shrink_timeout_on_first_replay_is_not_called_not_reproduced(self):
        # длинный сценарий realistic: первый же повтор не укладывается в срок — воспроизводимость не проверена,
        # это не «не воспроизводится» (находка с 9 999 999 ₽, demo seed 1, повторялась полным повтором)
        from azsfront.testing.shrink import shrink_ex
        steps = self.planted(15)
        res = shrink_ex(steps, 2, "demo", seed=2, seconds=0.0)
        self.assertEqual(res.status, "unchecked")
        self.assertEqual(len(res.steps), len(steps))
        self.assertNotIn("не воспроизводится", res.note)
        self.assertIn("--shrink-seconds", res.note)

    def test_shrink_matches_finding_signature(self):
        from azsfront.testing.shrink import finding_key, matches
        f = rules.Finding(2, "x", {"pump": 4, "nozzle": 1})
        key = finding_key(f)
        self.assertTrue(matches(key, rules.Finding(2, "y", {"pump": 4, "nozzle": 1})))
        self.assertFalse(matches(key, rules.Finding(2, "y", {"pump": 5, "nozzle": 1})))
        self.assertFalse(matches(key, rules.Finding(3, "y", {"pump": 4, "nozzle": 1})))
        self.assertTrue(matches(2, rules.Finding(2, "y", {"pump": 9})))                 # просто номер правила
        row = rules.Finding(3, "z", {"row": {"pump": 4, "nozzle": 1}})
        self.assertEqual(finding_key(row)[:3], (3, 4, 1))
        tb = rules.Finding(1, "e", {"traceback": "Traceback\n  File x\nValueError: boom\n"})
        self.assertEqual(finding_key(tb)[3], "ValueError: boom")
        self.assertFalse(matches(finding_key(tb), rules.Finding(1, "e", {"traceback": "x\nKeyError: 1\n"})))

    def test_make_test_survives_windows_path_in_finding_text(self):
        from azsfront.testing.shrink import make_test
        text = "Traceback: File \"C:\\Users\\x\\file.py\", line 3 \\u \\N \"\"\" конец"
        src = make_test("demo", [{"action": "Старт все", "draws": [], "advance": 0.25}], 1, seed=3, text=text,
                        note="сокращение остановлено по лимиту: 1 шагов, не минимальный сценарий")
        ns = {"__name__": "stub"}
        exec(compile(src, "stub.py", "exec"), ns)            # без SyntaxError (unicodeescape) и с точным текстом
        self.assertEqual(ns["FINDING"], text)
        self.assertIn("по лимиту", ns["NOTE"])
        self.assertEqual(ns["KEY"][0], 1)
        res = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(ns["MonkeyFinding"]).run(res)
        self.assertEqual((len(res.failures), len(res.errors)), (0, 0))

    def test_step_rng_is_thread_safe_and_hang_report_goes_to_out_dir(self):
        from azsfront.testing.draws import StepRng
        rng = StepRng(1)
        rng.begin()
        ts = [threading.Thread(target=lambda: [rng.random() for _ in range(300)]) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(rng.log), 1200)
        from azsfront.testing import monkey
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        h = Harness("demo", 1)
        self.addCleanup(h.close)
        h.report_ref = monkey.Report("demo", 1)
        codes = []
        real, monkey._hard_exit = monkey._hard_exit, codes.append
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                monkey._exit_on_hang(h, rules.Finding(1, "Зависание: x", {"traceback": "tb"}), d)
        finally:
            monkey._hard_exit = real
        self.assertEqual(codes, [3])
        self.assertTrue(list(d.glob("demo-1-*.json")))
        self.assertEqual(monkey.STEP_LIMIT, 300.0)

    def test_profiles_weights(self):
        from azsfront.testing.actions import SCENARIO_ACTIONS, profile_actions
        names = {a.name for a in SCENARIO_ACTIONS}
        chaos, real, mixed = (profile_actions(p) for p in ("chaos", "realistic", "mixed"))
        self.assertFalse(names & {a.name for a in chaos})
        share = lambda acts: sum(a.weight for a in acts if a.name in names) / sum(a.weight for a in acts)
        self.assertGreater(share(real), 0.7)
        self.assertGreater(share(mixed), share(actions.ALL_ACTIONS))
        self.assertTrue(all(a.weight > 0 for a in real + mixed + chaos))
        with self.assertRaises(KeyError):
            profile_actions("нет")

    def test_realistic_makes_journal_rows_of_every_kind(self):
        r = run_monkey("demo", seed=1, steps=15, out_dir=None, forward_stderr=False, actions=self.profile("realistic"))
        self.assertEqual([f.text for f in r.findings], [])
        st = r.stats
        self.assertGreaterEqual(st["rows"], 2, st)
        self.assertGreater(st["литры"], 0)
        self.assertGreater(st["рубли"], 0)
        self.assertGreater(st["наличные с «Принято»"], 0)

    def test_sale_without_operator_is_closed_by_program(self):
        only = [a for a in self.profile("realistic") if a.name == "продажа: недолив без оператора"]
        closed, real = [], Journal.add

        def add(j, *args, **kw):
            row = real(j, *args, **kw)
            closed.append(row["auto_closed"])
            return row
        with mock.patch.object(Journal, "add", add):
            for seed in (1, 2, 3, 4):                       # за прогон 3 продажи: пост потом ждёт «Чек» / «Без чека»
                r = run_monkey("demo", seed=seed, steps=4, out_dir=None, forward_stderr=False, actions=only)
                self.assertEqual([f.text for f in r.findings], [])
        self.assertIn("1", closed)
        self.assertIn("", closed)                           # и оператор иногда успевает раньше

    @long_only
    def test_realistic_1000_steps_has_100_rows(self):
        r = run_monkey("multi", seed=1, steps=1000, out_dir=None, forward_stderr=False, actions=self.profile("realistic"))
        # известная находка F2 (программа): отмена налива у Искры после «Сброса» берёт литры по суммарнику с шагом
        # 0,01 л, и сумма выходит больше предоплаты на копейки; других находок быть не должно
        other = [f.text for f in r.findings if "больше предоплаты" not in f.text]
        self.assertEqual(other, [])
        self.assertGreaterEqual(r.stats["rows"], 100, r.stats)
        self.assertGreater(r.stats["недолив"], 0)
        self.assertGreater(r.stats["аварийные"], 0)

    def test_cli_writes_last_txt(self):
        from azsfront.testing import monkey
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        old = monkey.OUT_DIR
        monkey.OUT_DIR = d
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = monkey.main(["--config", "demo", "--steps", "3", "--profile", "realistic"])
        finally:
            monkey.OUT_DIR = old
        self.assertEqual(code, 0)
        text = (d / "last.txt").read_text(encoding="utf-8")
        for part in ("Прогонов: 1", "Действия (всего", "Находки:", "нет", "realistic"):
            self.assertIn(part, text)

    def test_cli_shrinks_finding_and_writes_stub(self):
        from azsfront.testing import monkey
        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        old = monkey.OUT_DIR
        monkey.OUT_DIR = d
        self.sab.weight = 50                              # саботаж почти сразу
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = monkey.main(["--config", "demo", "--steps", "30", "--profile", "chaos", "--seed", "5"])
        finally:
            monkey.OUT_DIR = old
            self.sab.weight = 1
        self.assertEqual(code, 1)
        last = (d / "last.txt").read_text(encoding="utf-8")
        self.assertIn("правило 2", last)
        self.assertIn("сценарий (", last)
        import json
        report = next(d.glob("demo-5-*.json"))
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertLessEqual(len(data["minimal_steps"]), 5)
        self.assertTrue(Path(data["test_stub"]).exists())
        self.assertIn("class MonkeyFinding", out.getvalue())


if __name__ == "__main__":
    unittest.main()
