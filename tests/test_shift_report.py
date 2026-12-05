import unittest
from datetime import datetime
from decimal import Decimal as D
from unittest import mock

from azsfront.controller import Journal
from azsfront.reports.doc import GROUP, SUBTOTAL, Heading, Table
from azsfront.reports.html_out import to_html
from azsfront.reports.shift_report import shift_doc, shift_report
from azsfront.shift.journal import ShiftJournal
from azsfront.shift.model import CashMovement, CounterReading
from azsfront.levels.journal import Measure, Receipt, TankJournal

CFG = {"station": "АЗС Тест",
       "payments": {"Наличные": {"kind": "cash", "default": True}, "Карта": {"kind": "cashless"},
                    "технологический отпуск": {"kind": "cash", "tech": True}}}


def put(j, finished, payment, volume, amount, fuel="АИ-95", pump=1, nozzle=1):
    with j.lock:
        j.db.execute("INSERT INTO fills (started, finished, pump, nozzle, fuel, volume, amount, payment)"
                     " VALUES (?,?,?,?,?,?,?,?)", (finished, finished, pump, nozzle, fuel, volume, amount, payment))
        j.db.commit()


class ShiftReportTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:")
        self.addCleanup(self.j.close)
        self.sj = ShiftJournal(self.j)

    def closed_shift(self, end=D("110")):
        s = self.sj.open("Иванов И.И.", "123", "2026-10-21T08:00:00")
        self.sj.set_counters(s.id, "start", [CounterReading(1, 1, "АИ-95", D("100"))])
        put(self.j, "2026-10-21T09:00:00", "Наличные", "6.00", "300.00")
        put(self.j, "2026-10-21T10:00:00", "Карта", "4.00", "200.00")
        put(self.j, "2026-10-21T11:00:00", "технологический отпуск", "2.50", "0.00")
        self.sj.set_counters(s.id, "end", [CounterReading(1, 1, "АИ-95", end)])
        return self.sj.close(s.id, "Иванов И.И.", "123", "2026-10-21T20:00:00", True, 7)

    def test_report_sections(self):
        s = self.closed_shift(D("112.5"))
        self.sj.save_cash(s.id, CashMovement(to_bank=D("100"), saved_at="x"))
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 21, 0))
        html = to_html(shift_doc(r, "АЗС Тест"))
        for t in ("АЗС Тест", "№ 1", "Старший смены", "Смену принял", "300,00", "200,00", "2,50"):
            self.assertIn(t, html)
        for t in ("в норме", "Z-отчёт", "Смену сдал", "Чеки и Z-отчёт", "Итого наличные"):
            self.assertNotIn(t, html)
        self.assertNotIn("Не введено движение", html)
        self.assertEqual(r.cash_total, D("300.00"))
        self.assertEqual(r.cashless_total, D("200.00"))
        self.assertEqual(r.tech_liters, D("2.50"))
        self.assertEqual(r.cash.to_next, D("200.00"))

    def sections(self, r, name, config=CFG):
        doc = shift_doc(r, "А", config=config)
        i = [k for k, s in enumerate(doc.sections) if isinstance(s, Heading) and s.text == name][0]
        return doc, doc.sections[i + 1]

    def test_counters_grouped(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        self.sj.set_counters(s.id, "start", [CounterReading(1, 1, "АИ-95", D("100")),
                                             CounterReading(1, 2, "АИ-95", D("200")),
                                             CounterReading(2, 1, "АИ-92", D("50"))])
        put(self.j, "2026-10-21T09:00:00", "Наличные", "6.00", "300.00")
        self.sj.set_counters(s.id, "end", [CounterReading(1, 1, "АИ-95", D("120")),
                                           CounterReading(1, 2, "АИ-95", D("200")),
                                           CounterReading(2, 1, "АИ-92", D("50"))])
        s = self.sj.close(s.id, "И", "1", "2026-10-21T20:00:00", True, 7)
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 21, 0))
        doc, t = self.sections(r, "Показания счётчиков раздаточных мест")
        self.assertEqual([c.title for c in t.cols], ["ТРК", "Пист.", "Начало, л", "Конец, л", "По счётчику, л",
                                                      "По программе, л", "Разница, л", "Сверка"])
        groups = [x.values[0] for x in t.rows if x.kind == GROUP]
        self.assertEqual(groups, ["АИ-95", "АИ-92"])
        sub = [x for x in t.rows if x.kind == SUBTOTAL]
        self.assertEqual(sub[0].values[0], "Итого АИ-95")
        self.assertEqual(sub[0].values[5], D("6.00"))
        self.assertEqual(t.total.values[0], "ИТОГО")
        data = [x for x in t.rows if not x.kind]
        self.assertTrue(data[0].alarm)
        self.assertIn("перелив", data[0].values[-1])
        self.assertEqual(data[2].values[-1], "")
        self.assertFalse(data[2].alarm)
        self.assertNotIn("Разница по ТРК", to_html(doc))
        self.assertTrue(doc.portrait and doc.compact)

    def test_counter_subtotal_none(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        self.sj.set_counters(s.id, "start", [CounterReading(1, 1, "АИ-95", None),
                                             CounterReading(1, 2, "АИ-95", D("200"))])
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 10, 0))
        _, t = self.sections(r, "Показания счётчиков раздаточных мест")
        sub = [x for x in t.rows if x.kind == SUBTOTAL][0]
        self.assertIsNone(sub.values[2])
        self.assertIsNone(t.total.values[2])

    def test_sales_cash_cashless_columns(self):
        s = self.closed_shift()
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 21, 0))
        _, t = self.sections(r, "Расшифровка реализации")
        self.assertEqual([c.title for c in t.cols], ["Основание", "Литры", "Наличные, ₽", "Безналичные, ₽",
                                                      "Скидка, ₽"])
        by = {x.values[0]: x.values for x in t.rows if not x.kind}
        self.assertEqual(by["Наличные"][2:4], [D("300.00"), ""])
        self.assertEqual(by["Карта"][2:4], ["", D("200.00")])
        self.assertEqual(by["технологический отпуск"][1:4], [D("2.50"), "", ""])
        self.assertEqual(t.total.values[0], "ИТОГО")
        self.assertEqual(t.total.values[2], r.cash_total)
        self.assertEqual(t.total.values[3], r.cashless_total)
        self.assertIn("Общий итог", [x.values[0] for x in t.rows if x.kind == GROUP])

    def test_sales_unknown_basis(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        put(self.j, "2026-10-21T09:00:00", "Старое", "3.00", "150.00")
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 10, 0))
        _, t = self.sections(r, "Расшифровка реализации")
        row = [x.values for x in t.rows if not x.kind and x.values[0] == "Старое"][0]
        self.assertEqual(row[1:4], [D("3.00"), "", ""])

    def test_sales_basis_without_kind(self):
        cfg = {"station": "А", "payments": {"Наличные": {"kind": "cash"}, "Без вида": {"default": True}}}
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        put(self.j, "2026-10-21T09:00:00", "Наличные", "6.00", "300.00")
        put(self.j, "2026-10-21T09:30:00", "Без вида", "3.00", "150.00")
        r = shift_report(self.sj, self.j, cfg, s, datetime(2026, 10, 21, 10, 0))
        _, t = self.sections(r, "Расшифровка реализации", cfg)
        row = [x.values for x in t.rows if not x.kind and x.values[0] == "Без вида"][0]
        self.assertEqual(row[2:4], ["", ""])
        self.assertEqual(t.total.values[2], r.cash_total)
        self.assertEqual(t.total.values[2], D("300.00"))

    def test_empty_shift(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 10, 0))
        doc = shift_doc(r, "А", config=CFG)
        to_html(doc)
        for name in ("Показания счётчиков раздаточных мест", "Расшифровка реализации"):
            _, t = self.sections(r, name)
            self.assertFalse([x for x in t.rows if not x.kind])

    def test_overfill_red_and_no_cash(self):
        s = self.closed_shift(D("120"))
        html = to_html(shift_doc(shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 21, 0)), "А"))
        self.assertIn("перелив", html)
        self.assertIn("color:#c00", html)
        self.assertIn("Не введено движение наличных денег", html)

    def test_no_receipts_and_outside_fields(self):
        """Чеки и наливы вне смены в отчёт больше не выводятся."""
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 9, 0))
        self.assertFalse(hasattr(r, "receipts") or hasattr(r, "outside"))
        html = to_html(shift_doc(r, "А"))
        for t in ("Напечатано", "вне смены"):
            self.assertNotIn(t, html)

    def test_accepted_from_previous_shift(self):
        a = self.sj.open("И", "1", "2026-10-20T08:00:00")
        put(self.j, "2026-10-20T09:00:00", "Наличные", "5.00", "250.00")
        self.sj.close(a.id, "И", "1", "2026-10-20T20:00:00", True, 1)
        b = self.sj.open("И", "1", "2026-10-21T08:00:00")
        self.sj.save_cash(b.id, CashMovement(saved_at="x"))
        b = self.sj.close(b.id, "И", "1", "2026-10-21T20:00:00", True, 2)
        r = shift_report(self.sj, self.j, CFG, b, datetime(2026, 10, 22))
        self.assertEqual(r.cash.accepted_from_prev, D("250.00"))
        # старый отчёт: «принято» у первой смены — 0, а не итог последней
        r0 = shift_report(self.sj, self.j, CFG, self.sj.get(a.id), datetime(2026, 10, 22))
        self.assertIsNone(r0.cash)



    def test_file_stem_and_head(self):
        s = self.closed_shift()
        now = datetime(2026, 10, 21, 21, 0)
        doc = shift_doc(shift_report(self.sj, self.j, CFG, s, now), "АЗС Тест", by="Петров", now=now)
        self.assertEqual(doc.file_stem, "Сменный отчёт №1 21_10_2026 08_00 — 21_10_2026 20_00")
        self.assertEqual(doc.head[:3], ["АЗС: АЗС Тест", "Период: 21.10.2026 08:00 — 21.10.2026 20:00",
                                        "Старший смены: Иванов И.И."])
        self.assertIn("Сформировал: Петров, 21.10.2026 21:00", doc.head)

    def test_file_stem_open_shift_uses_now(self):
        s = self.sj.open("И", "1", "2026-10-20T08:00:00")
        now = datetime(2026, 10, 20, 9, 30)
        doc = shift_doc(shift_report(self.sj, self.j, CFG, s, now), "А", now=now)
        self.assertEqual(doc.file_stem, "Сменный отчёт №1 20_10_2026 08_00 — 20_10_2026 09_30")

    CFG_T = {**CFG, "tanks": [{"number": 1, "fuel": "АИ-92", "capacity": 10000, "volume": 6500}],
             "lines": [{"name": "л", "nozzles": [{"addr": 1, "pump": 1, "number": 1, "fuel": "АИ-92",
                                                  "price": "69.50"}]}]}

    def test_past_shift_tanks_at_its_close(self):
        """Прошлая смена: резервуары на её закрытие, а не текущие и без «не сохранён»."""
        TankJournal(self.j).add_measure(Measure(tank=1, at=datetime(2026, 10, 20, 7, 0), user="u",
                                                volume_l=D("6000")))
        a = self.sj.open("И", "1", "2026-10-20T08:00:00")
        put(self.j, "2026-10-20T09:00:00", "Наличные", "100.00", "0", fuel="АИ-92")
        a = self.sj.close(a.id, "И", "1", "2026-10-20T20:00:00", True, 1)
        b = self.sj.open("И", "1", "2026-10-21T08:00:00")
        put(self.j, "2026-10-21T09:00:00", "Наличные", "500.00", "0", fuel="АИ-92")
        now = datetime(2026, 10, 21, 12, 0)
        ra, rb = (shift_report(self.sj, self.j, self.CFG_T, s, now) for s in (a, b))
        self.assertEqual(ra.tanks[0].cols["calc"].volume_l, D("5900"))
        self.assertEqual(rb.tanks[0].cols["start"].volume_l, D("5900"))
        self.assertEqual(rb.tanks[0].cols["calc"].volume_l, D("5400"))
        html = to_html(shift_doc(ra, "А"))
        self.assertNotIn("не сохранён", html)
        self.assertEqual(ra.tanks_error, "")

    TANK_COLS = ["Показатель", "На начало", "Поступило", "Расход ТРК", "Расч. на конец", "Факт на конец", "Разница",
                 "Плотн., кг/м³", "Темп., °C", "Вода"]

    def test_tanks_section_current_shift(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        html = to_html(shift_doc(r, "А"))
        for t in ("Отчёт по резервуарному парку", "№ 1 (АИ-92)", "Факт на конец", "Уровень, мм"):
            self.assertIn(t, html)
        for t in ("Резервуарный парк", "по математическому уровнемеру", "Параметр", "Расшифровка поступлений ГСМ"):
            self.assertNotIn(t, html)
        tail = html[html.index("Отчёт по резервуарному парку"):html.index("Инкассация и наличные")]
        self.assertNotIn("color:#c00", tail)

    def test_tanks_one_table(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        doc, t = self.sections(r, "Отчёт по резервуарному парку", self.CFG_T)
        self.assertEqual([c.title for c in t.cols], self.TANK_COLS)
        self.assertEqual([(x.kind, x.values[0]) for x in t.rows],
                         [(GROUP, "№ 1 (АИ-92)"), ("", "Уровень, мм"), ("", "Объём, л"), ("", "Масса, кг")])
        self.assertEqual(sum(isinstance(x, Table) for x in doc.sections), 3)   # счётчики, реализация, парк (наличных нет)
        self.assertTrue(all(len(x.values) == 10 for x in t.rows[1:]))

    def test_tanks_end_density_fact_else_calc(self):
        tj = TankJournal(self.j)
        tj.add_measure(Measure(tank=1, at=datetime(2026, 10, 21, 7, 0), user="u", volume_l=D("6000"),
                               density=D("740"), temperature=D("10")))
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        now = datetime(2026, 10, 21, 12, 0)
        _, t = self.sections(shift_report(self.sj, self.j, self.CFG_T, s, now), "Отчёт по резервуарному парку",
                             self.CFG_T)
        vol = [x for x in t.rows if x.values[0] == "Объём, л"][0].values
        self.assertEqual(vol[1], D("6000"))
        self.assertEqual(vol[7:9], [D("740"), D("10")])            # замера в смене нет: плотность из «расч.»
        tj.add_measure(Measure(tank=1, at=datetime(2026, 10, 21, 9, 0), user="u", volume_l=D("5900"),
                               density=D("745"), temperature=D("12")))
        _, t = self.sections(shift_report(self.sj, self.j, self.CFG_T, s, now), "Отчёт по резервуарному парку",
                             self.CFG_T)
        vol = [x for x in t.rows if x.values[0] == "Объём, л"][0].values
        self.assertEqual(vol[7:9], [D("745"), D("12")])            # плотность из «факт»
        mass = [x for x in t.rows if x.values[0] == "Масса, кг"][0].values
        self.assertEqual(mass[7:], ["", "", ""])
        lvl = [x for x in t.rows if x.values[0] == "Уровень, мм"][0].values
        self.assertEqual(lvl[7:9], ["", ""])

    def add_receipt(self, tank=1, **kw):
        base = dict(tank=tank, started_at=datetime(2026, 10, 21, 9, 0), at=datetime(2026, 10, 21, 9, 30), user="u",
                    accepted_l=D("1000"), doc_l=D("1005"), density=D("750"), temperature=D("12"))
        TankJournal(self.j).add_receipt(Receipt(**{**base, **kw}))

    def test_receipts_section(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        self.add_receipt()
        self.add_receipt(at=datetime(2026, 10, 21, 8, 30), started_at=datetime(2026, 10, 21, 8, 10),
                         accepted_l=D("500"), doc_l=None, density=D("740"))
        r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        self.assertEqual([x.at.hour * 60 + x.at.minute for x in r.fuel_receipts], [510, 570])
        doc, t = self.sections(r, "Расшифровка поступлений ГСМ", self.CFG_T)
        self.assertEqual([c.title for c in t.cols], [
            "Начало", "Конец", "Рез.", "Док. л", "Док. пл.", "Док. кг", "Док. °C", "Прин. л",
            "Прин. пл.", "Прин. кг", "Прин. °C"])
        self.assertEqual(len(t.rows), 2)
        first, second = t.rows[0].values, t.rows[1].values
        self.assertEqual(first[2:4], [1, None])
        self.assertEqual(first[9], D("370.0"))
        self.assertEqual(second[3], D("1005"))
        self.assertEqual(second[4], None)               # нет плотности по документу
        self.assertEqual(second[9], D("750.0"))
        self.assertEqual(t.total.values[0], "ИТОГО")
        self.assertEqual((t.total.values[3], t.total.values[7], t.total.values[9]), (None, D("1500"), D("1120.0")))   # у одного приёма нет документа: итог по документу неизвестен
        heads = [x.text for x in doc.sections if isinstance(x, Heading)]
        self.assertEqual(heads[-3:], ["Отчёт по резервуарному парку", "Расшифровка поступлений ГСМ",
                                      "Инкассация и наличные"])

    def test_no_receipts_no_section(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        self.assertEqual(r.fuel_receipts, [])
        self.assertNotIn("Расшифровка поступлений ГСМ", to_html(shift_doc(r, "А")))

    def test_receipt_without_density(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        self.add_receipt(density=None)
        r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        _, t = self.sections(r, "Расшифровка поступлений ГСМ", self.CFG_T)
        self.assertIsNone(t.rows[0].values[9])
        self.assertIsNone(t.total.values[9])

    def test_receipts_error_goes_to_tanks_error(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        with mock.patch.object(TankJournal, "receipts_between", side_effect=ValueError("битый приём")):
            r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        html = to_html(shift_doc(r, "А"))
        self.assertIn("Резервуары: битый приём", html)
        self.assertNotIn("Расшифровка поступлений ГСМ", html)

    def test_no_tanks(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        r = shift_report(self.sj, self.j, CFG, s, datetime(2026, 10, 21, 10, 0))
        self.assertEqual(r.tanks, [])
        self.assertIn("Резервуары не заданы", to_html(shift_doc(r, "А")))

    def test_tanks_error_other_sections_remain(self):
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        with mock.patch("azsfront.reports.shift_report.shift_tanks", side_effect=ValueError("плохая запись")):
            r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        html = to_html(shift_doc(r, "А"))
        self.assertEqual(r.tanks, [])
        self.assertIn("Резервуары: плохая запись", html)
        for t in ("Показания счётчиков", "Расшифровка реализации", "Инкассация и наличные"):
            self.assertIn(t, html)
        self.assertNotIn("Резервуары не заданы", html)

    def test_shift_report_uses_tj(self):
        """Остаток в отчёте — от последнего базового замера."""
        s = self.sj.open("И", "1", "2026-10-21T08:00:00")
        put(self.j, "2026-10-21T09:00:00", "Наличные", "10.00", "0", fuel="АИ-92")
        TankJournal(self.j).add_measure(Measure(tank=1, at=datetime(2026, 10, 21, 9, 30), user="u",
                                                volume_l=D("6000")))
        r = shift_report(self.sj, self.j, self.CFG_T, s, datetime(2026, 10, 21, 10, 0))
        self.assertEqual(r.tanks[0].cols["fact"].volume_l, D("6000"))


if __name__ == "__main__":
    unittest.main()
