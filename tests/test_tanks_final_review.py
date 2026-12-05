"""Итоговое ревью резервуаров и уровнемеров: исправления одной волной (offscreen)."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMenu  # noqa: E402

from azsfront.controller import Station, default_config  # noqa: E402
from azsfront.levels.base import TankReading, make_gauges  # noqa: E402
from azsfront.levels.calfiles import KIND_CM, load_points  # noqa: E402
from azsfront.levels.journal import TankJournal  # noqa: E402
from azsfront.levels.mathgauge import MathGauge  # noqa: E402
from azsfront.levels.service import GaugeService  # noqa: E402
from azsfront.stationcfg import migrate, runtime  # noqa: E402
from azsfront.tanks import load_tanks, sold_between, tank_for, tank_views  # noqa: E402
from azsfront.ui.settings.calibration import CalibrationDialog  # noqa: E402
from azsfront.ui.tankspage import MeasureDialog, ReceiptDialog, TanksDetailPage  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from tests.qt_app import qapp  # noqa: E402
from tests.test_gauge_service import FakeGauge  # noqa: E402
from tests.test_workstation import _journal, tearDownModule  # noqa: E402,F401

app = qapp()

T0 = datetime(2026, 10, 21, 8, 0, 0)
NOW = datetime(2026, 10, 21, 12, 0, 0)
TANK = {"number": 1, "fuel": "АИ-92", "capacity": 10000,
        "calibration": {"points": [[0, 0], [500, 5000], [1000, 10000]]}}


def put(j, finished, volume, pump=1, nozzle=1, fuel="АИ-92", payment="наличные"):
    j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment) "
                 "VALUES (?,?,?,?,?,?,?,?)", (finished, finished, pump, nozzle, fuel, volume, "0", payment))
    j.db.commit()


class MigratedBindingTest(unittest.TestCase):
    """1. Мигрированный конфиг (`pumps[].nozzles[].tank`): два резервуара одной марки, явная привязка."""

    def setUp(self):
        cfg = migrate(default_config())[0]
        for t in cfg["tanks"][:2]:
            t.update(fuel="АИ-92", volume=5000, since=T0.isoformat())
        cfg["tanks"] = cfg["tanks"][:2]
        cfg["levelgauges"] = []
        self.cfg = cfg                                    # ТРК 1 пист. 1 -> резервуар 1 (после migrate)
        self.j = _journal()
        self.tj = TankJournal(self.j)
        put(self.j, (T0 + timedelta(hours=1)).isoformat(), "100")

    def test_tank_for_reads_pumps_format(self):
        tanks = load_tanks(self.cfg)
        self.assertEqual(tank_for(1, 1, "АИ-92", self.cfg, tanks).number, 1)
        self.assertEqual(tank_for(1, 1, "АИ-92", runtime(self.cfg), tanks).number, 1)

    def test_math_gauge_raw_config_agrees_with_shift_report(self):
        gauges = make_gauges(self.cfg, self.j, self.tj, set())            # как в MainMenu: сырой конфиг
        math = next(g for g in gauges if isinstance(g, MathGauge))
        got = {r.tank: r.volume_l for r in math.read()}
        report = {v.number: v.remaining for v in tank_views(runtime(self.cfg), self.j, set(), 95, self.tj)}
        self.assertEqual(got, {1: D(4900), 2: D(5000)})
        self.assertEqual(got, report)
        self.assertEqual(sold_between(self.cfg, self.j, set(), 1, T0, NOW), D(100))
        self.assertEqual(sold_between(runtime(self.cfg), self.j, set(), 1, T0, NOW), D(100))


class _PageBase(unittest.TestCase):
    def setUp(self):
        self.cfg = default_config()
        self.cfg["tanks"] = [dict(TANK, volume=3000)]
        self.cfg["levelgauges"] = []
        self.j = _journal()
        self.tj = TankJournal(self.j)
        self.svc = GaugeService([FakeGauge([TankReading(tank=1, at=NOW, volume_l=D(3000), level_mm=D(300))],
                                           tanks=(1,))], self.cfg)
        self.svc.poll_once(True)
        self.toggled = []
        self.page = TanksDetailPage(self.cfg, self.svc, self.tj, 95, lambda: "Иван", self.toggled.append,
                                    set(), self.j)


class ContextMenuTest(_PageBase):
    """2. Правый щелчок по строке — то же меню блокировки, а не мгновенное переключение."""

    def _click(self, pick):
        seen = []

        def fake_exec(menu, *a):
            seen.append([a.text() for a in menu.actions()])
            return menu.actions()[0] if pick else None
        class FakeMenu(QMenu):
            exec = fake_exec
        t = self.page.table
        with mock.patch("azsfront.ui.tankspage.QMenu", FakeMenu):
            t.customContextMenuRequested.emit(QPoint(5, t.rowViewportPosition(0) + 3))
        return seen

    def test_menu_cancel_does_nothing(self):
        seen = self._click(False)
        self.assertEqual(seen, [["Заблокировать резервуар"]])
        self.assertEqual(self.toggled, [])

    def test_menu_choice_toggles(self):
        self._click(True)
        self.assertEqual(self.toggled, [1])

    def test_menu_text_when_blocked(self):
        self.tj.block(1, "и", NOW)
        self.assertEqual(self._click(False), [["Разблокировать резервуар"]])


class NonModalReceiptTest(_PageBase):
    """3. Приём и замер — немодальные; второй «Приём» того же резервуара не открывает второй диалог."""

    def tearDown(self):
        for d in QApplication.topLevelWidgets():
            if isinstance(d, (ReceiptDialog, MeasureDialog)):
                d.close()

    def test_open_receipt_blocks_exit(self):
        """Открытый приём — незавершённая операция: выход и применение настроек запрещены, пока окно открыто."""
        st = Station(self.cfg, self.j)
        w = Workstation(st, self.cfg, self.j, gauges=self.svc, tank_journal=self.tj)
        self.addCleanup(w.close)
        self.addCleanup(w.shutdown)
        w.show()
        w.open_page("Резервуары подробно")
        page = w.overlay.body
        page.btn_receipt.click()
        tank = page.selected_tank()
        self.assertIn(f"Резервуар {tank} — приём", w.active_operations())
        self.assertFalse(w.confirm_exit())
        for d in QApplication.topLevelWidgets():
            if isinstance(d, ReceiptDialog):
                d.close()
        self.assertNotIn(f"Резервуар {tank} — приём", w.active_operations())

    def test_receipt_non_modal_single(self):
        st = Station(self.cfg, self.j)
        w = Workstation(st, self.cfg, self.j, gauges=self.svc, tank_journal=self.tj)
        self.addCleanup(w.close)
        self.addCleanup(w.shutdown)
        w.show()
        w.open_page("Резервуары подробно")
        page = w.overlay.body
        page.btn_receipt.click()                            # без exec(): вернулись сразу
        opened = [d for d in QApplication.topLevelWidgets() if isinstance(d, ReceiptDialog) and d.isVisible()]
        self.assertEqual(len(opened), 1)
        d = opened[0]
        self.assertEqual(d.windowModality(), Qt.NonModal)
        self.assertFalse(d.isModal())
        self.assertIsNone(QApplication.activeModalWidget())
        self.assertIs(d.parent(), w)                        # родитель — окно «Управления»
        page.btn_receipt.click()
        again = [x for x in QApplication.topLevelWidgets() if isinstance(x, ReceiptDialog) and x.isVisible()]
        self.assertEqual(again, [d])
        page.btn_measure.click()                            # окно принимает действия при открытом приёме
        ms = [x for x in QApplication.topLevelWidgets() if isinstance(x, MeasureDialog) and x.isVisible()]
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0].windowModality(), Qt.NonModal)


class SubMeasureTest(_PageBase):
    """4. Замер внутри приёма не пишет всю поставку как «Расхождение»."""

    def test_sub_measure_no_diff(self):
        def fake_exec(dlg):
            dlg.level_edit.setText("800")
            dlg._accept()
            return QDialog.Accepted
        d = self.page.make_receipt_dialog(1)
        with mock.patch.object(MeasureDialog, "exec", fake_exec):
            d._take("before")
            d._take("after")
        self.assertEqual((d.after.calc_l, d.after.diff_l), (None, None))
        self.assertEqual((d.before.calc_l, d.before.diff_l), (None, None))
        self.assertEqual(d.after.volume_l, D(8000))


class CalibrationButtonsTest(unittest.TestCase):
    """5. Кнопки по-русски; Enter в «Проверке по таблице» не закрывает окно."""

    def test_russian_and_enter(self):
        d = CalibrationDialog({"number": 1, "fuel": "АИ-92", "capacity": 10000,
                               "calibration": {"points": [[0, 0], [100, 1000], [200, 2000], [300, 3000]]}}, [])
        box = d.findChild(QDialogButtonBox)
        self.assertEqual(box.button(QDialogButtonBox.Ok).text(), "ОК")
        self.assertEqual(box.button(QDialogButtonBox.Cancel).text(), "Отмена")
        d.show()
        d.check_level.setFocus()
        QTest.keyClick(d.check_level, Qt.Key_Return)
        QTest.keyClick(d.check_volume, Qt.Key_Enter)
        self.assertTrue(d.isVisible())
        self.assertNotEqual(d.result(), QDialog.Accepted)
        d.reject()


class CalfileHeaderTest(unittest.TestCase):
    """6. Шапка с буквами и двумя числами до первой пары не становится точкой."""

    def test_header_with_two_numbers(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "g.txt"
            p.write_text("Резервуар 1 АИ-92\n0 0\n1 10\n2 20\n3 30\n", encoding="cp1251")
            self.assertEqual(load_points(p, KIND_CM), [(0, D(0)), (10, D(10)), (20, D(20)), (30, D(30))])


class OverfillAskTest(_PageBase):
    """7. Принято больше свободного объёма — вопрос; «Да» пишет, «Нет» — нет."""

    def test_overfill_asks(self):
        d = self.page.make_receipt_dialog(1)                # свободно 10000 × 95 % − 3000 = 6500 л
        d.ttn_l_edit.setText("7000")
        asked = []
        with mock.patch.object(ReceiptDialog, "ask_yes", lambda _p, text: asked.append(text) or False):
            d._accept()
        self.assertIsNone(d.result())
        self.assertEqual(self.tj.events(1), [])
        self.assertEqual(asked, ["Принято 7 000,00 л больше свободного объёма 6 500,00 л. Записать?"])
        with mock.patch.object(ReceiptDialog, "ask_yes", lambda _p, text: True):
            d._accept()
        self.assertIsNotNone(d.result())
        self.assertEqual(len(self.tj.events(1)), 1)

    def test_within_free_no_question(self):
        d = self.page.make_receipt_dialog(1)
        d.ttn_l_edit.setText("6000")
        with mock.patch.object(ReceiptDialog, "ask_yes", side_effect=AssertionError("не спрашивать")):
            d._accept()
        self.assertIsNotNone(d.result())


if __name__ == "__main__":
    unittest.main()
