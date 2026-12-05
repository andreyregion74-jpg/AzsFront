"""Новый формат config.json: перевод старого, сборка для станции, проверки при сохранении."""

import copy
import json
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.protocols.common import PresetKind, Rejected, State  # noqa: E402
from azsfront.stationcfg import check, is_legacy, migrate, runtime  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from azsfront.controller import load_config  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from ws_helpers import close_ws  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

_journals: list = []                    # закрываются после модуля — без ResourceWarning в выводе


def _journal() -> Journal:
    j = Journal(":memory:")
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()


def user_like_config() -> dict:
    """Старый конфиг как на ПК пользователя: одна линия АЗТ, у АИ-92 цены 61.50 и 0.00."""
    rows = [(1, 1, 1, "АИ-92", "61.50"), (2, 1, 2, "АИ-95", "69.50"), (3, 2, 1, "АИ-92", "61.50"),
            (4, 2, 2, "ДТ", "74.90"), (5, 3, 1, "АИ-92", "0.00"), (6, 4, 1, "АИ-92", "0.00")]
    return {
        "station": "АЗС",
        "payments": {"наличные": {"short": "НАЛ", "default": True},
                     "технологический отпуск": {"short": "ТЕХ", "tech": True}},
        "lines": [{"name": "Линия 1", "protocol": "topaz20", "port": "COM3", "baudrate": 4800, "bytesize": 7,
                   "parity": "E", "stopbits": 2, "currency_decimals": 2,
                   "nozzles": [{"addr": a, "pump": p, "number": n, "fuel": f, "price": pr}
                               for a, p, n, f, pr in rows]}],
    }


def tuples(line: dict) -> list:
    return [(n["addr"], n["pump"], n["number"], n["fuel"], str(n["price"])) for n in line["nozzles"]]


def new_cfg() -> dict:
    return migrate(default_config())[0]


class Migrate(unittest.TestCase):
    def test_migrate_user_like_config(self):
        old = user_like_config()
        before = copy.deepcopy(old)
        self.assertTrue(is_legacy(old))
        cfg, warns = migrate(old)
        self.assertFalse(is_legacy(cfg))
        self.assertEqual([f["name"] for f in cfg["fuels"]], ["АИ-92", "АИ-95", "ДТ"])
        self.assertEqual(cfg["fuels"][0]["price"], "61.50")
        self.assertTrue(all(f["code"] == f["no"] for f in cfg["fuels"]))
        self.assertEqual([f["no"] for f in cfg["fuels"]], [1, 2, 3])
        self.assertEqual(len(cfg["tanks"]), 3)
        self.assertEqual([p["number"] for p in cfg["pumps"]], [1, 2, 3, 4])
        self.assertTrue(any("АИ-92" in w and "0.00" in w for w in warns), warns)
        self.assertEqual(old, before)                                   # исходный словарь не изменён
        self.assertEqual(cfg["lines"][0]["pumps"][0], {"pump": 1, "addresses": {"1": 1, "2": 2}})
        self.assertNotIn("nozzles", cfg["lines"][0])
        self.assertEqual(cfg["lines"][0]["port"], "COM3")
        fuel = cfg["fuels"][0]
        self.assertEqual((fuel["unit"], fuel["subject"], fuel["section"], fuel["legal_entity"]),
                         ("л", "подакцизный товар", 1, None))
        # после сборки все пистолеты АИ-92 продают по одной цене
        self.assertEqual({n["price"] for n in runtime(cfg)["lines"][0]["nozzles"] if n["fuel"] == "АИ-92"},
                         {"61.50"})

    def test_migrate_keeps_existing_tanks_and_explicit_tank(self):
        old = user_like_config()
        old["tanks"] = [{"number": 7, "fuel": "АИ-92", "capacity": 25000, "volume": 100, "since": "2026-10-01T00:00:00"},
                        {"number": 8, "fuel": "АИ-92", "capacity": 5000, "volume": 50}]
        old["lines"][0]["nozzles"][2]["tank"] = 8                      # ТРК 2 пист. 1 — явно из резервуара 8
        cfg, _ = migrate(old)
        by_no = {t["number"]: t for t in cfg["tanks"]}
        self.assertEqual(by_no[7]["capacity"], 25000)
        self.assertEqual(by_no[7]["since"], "2026-10-01T00:00:00")
        self.assertEqual(by_no[8]["capacity"], 5000)
        self.assertEqual(sorted(by_no), [7, 8, 9, 10])                  # АИ-95 и ДТ — новые резервуары
        self.assertEqual(by_no[9]["capacity"], 10000)
        pumps = {p["number"]: p for p in cfg["pumps"]}
        self.assertEqual(pumps[1]["nozzles"][0]["tank"], 7)             # без явного — первый с этой маркой
        self.assertEqual(pumps[2]["nozzles"][0]["tank"], 8)             # явный сохранён
        self.assertEqual({k for k in ("height_mm", "dead_mm", "dead_l", "pipe_l")} - set(by_no[7]), set())

    def test_migrate_new_tanks_have_unknown_stock(self):
        old = user_like_config()
        old["tanks"] = [{"number": 1, "fuel": "АИ-92", "capacity": 25000, "volume": 100}]
        cfg, _ = migrate(old)
        by_no = {t["number"]: t for t in cfg["tanks"]}
        self.assertEqual(by_no[1]["volume"], 100)                       # старый резервуар — как был
        for no in (2, 3):                                               # АИ-95, ДТ — созданы переводом
            self.assertIsNone(by_no[no]["volume"])
            self.assertNotIn("since", by_no[no])

    def test_migrate_adds_cash_when_no_payment_basis(self):
        old = user_like_config()
        del old["payments"]
        cfg, _ = migrate(old)
        self.assertEqual(cfg["payments"]["наличные"],
                         {"short": "НАЛ", "kind": "cash", "fuel": True, "goods": True, "default": True, "code": "",
                          "receipt": True, "allow_no_receipt": False, "receipt_mode": "fact"})
        self.assertEqual(check(cfg)[0], [])
        old["payments"] = {"технологический отпуск": {"short": "ТЕХ", "tech": True}}   # только тех. отпуск
        cfg, _ = migrate(old)
        self.assertTrue(cfg["payments"]["наличные"]["default"])
        self.assertFalse(cfg["payments"]["технологический отпуск"].get("default"))
        self.assertEqual(check(cfg)[0], [])

    def test_migrate_guesses_cashless_kind_and_warns(self):
        old = user_like_config()
        old["payments"].update({"банковская карта": {"short": "БК"}, "топливная карта": {"short": "ТК"},
                                "Безнал": {"short": "Б/Н"}, "явный": {"short": "ЯВН", "kind": "cash"}})
        cfg, warns = migrate(old)
        kinds = {n: p["kind"] for n, p in cfg["payments"].items()}
        self.assertEqual((kinds["банковская карта"], kinds["топливная карта"], kinds["Безнал"]),
                         ("cashless", "cashless", "cashless"))
        self.assertEqual((kinds["наличные"], kinds["явный"]), ("cash", "cash"))
        text = " | ".join(warns)
        for name in ("банковская карта", "топливная карта", "наличные"):
            self.assertIn(f"«{name}»", text)
        self.assertNotIn("«явный»", text)
        self.assertNotIn("«технологический отпуск»", text)

    def test_comma_price(self):
        old = user_like_config()
        for n in old["lines"][0]["nozzles"]:
            n["price"] = n["price"].replace(".", ",")
        cfg, _ = migrate(old)
        self.assertEqual(cfg["fuels"][0]["price"], "61.50")
        cfg = new_cfg()
        cfg["fuels"][0]["price"] = "61,5"
        self.assertEqual(check(cfg), ([], []))
        self.assertEqual(runtime(cfg)["lines"][0]["nozzles"][0]["price"], "61.50")
        cfg["fuels"][0]["price"] = "61,5,0"
        errors, _ = check(cfg)
        self.assertTrue(any((p.page, p.field) == ("fuel", "price") for p in errors), errors)

    def test_check_tolerance(self):
        cfg = new_cfg()
        cfg["shift"] = {"counter_tolerance": "-1"}
        errors, _ = check(cfg)
        self.assertTrue(any((p.page, p.field) == ("control", "counter_tolerance") for p in errors), errors)
        self.assertTrue(any("Допуск расхождения счётчиков" in p.text for p in errors))
        cfg["shift"] = {"counter_tolerance": "abc"}
        self.assertTrue(any(p.field == "counter_tolerance" for p in check(cfg)[0]))
        cfg["shift"] = {"counter_tolerance": "0,2", "reports_dir": "  "}
        errors, _ = check(cfg)
        self.assertEqual([p.field for p in errors], ["reports_dir"])
        self.assertEqual(errors[0].text, "Укажите папку отчётов")
        cfg["shift"] = {"counter_tolerance": "0.2", "reports_dir": "data/reports"}
        self.assertEqual(check(cfg)[0], [])

    def test_migrate_warns_ambiguous_tank(self):
        old = user_like_config()
        old["tanks"] = [{"number": 7, "fuel": "АИ-92", "capacity": 25000, "volume": 100},
                        {"number": 8, "fuel": "АИ-92", "capacity": 5000, "volume": 50}]
        _, warns = migrate(old)
        self.assertTrue(any("ТРК 1 пист. 1" in w and "резервуар 7" in w for w in warns), warns)
        self.assertFalse(any("АИ-95" in w and "резервуар" in w for w in warns), warns)

    def test_migrate_new_format_is_copy(self):
        cfg = new_cfg()
        again, warns = migrate(cfg)
        self.assertEqual((again, warns), (cfg, []))
        self.assertIsNot(again, cfg)


class Runtime(unittest.TestCase):
    def test_runtime_roundtrip_equals_legacy(self):
        built = runtime(new_cfg())
        for got, want in zip(built["lines"], default_config()["lines"], strict=True):
            self.assertEqual(tuples(got), tuples(want))
            self.assertNotIn("pumps", got)
        self.assertIn("pumps", built)
        self.assertIn("fuels", built)

    def test_runtime_legacy_passthrough(self):
        self.assertEqual(runtime(default_config())["lines"], default_config()["lines"])

    def test_runtime_idempotent(self):
        once = runtime(new_cfg())
        self.assertEqual(runtime(once), once)


class Check(unittest.TestCase):
    def assertError(self, cfg, page, field=""):
        errors, _ = check(cfg)
        self.assertTrue(any(p.page == page and (not field or p.field == field) for p in errors),
                        f"нет ошибки на {page}/{field}: {errors}")

    def test_valid_config_has_no_problems(self):
        self.assertEqual(check(new_cfg()), ([], []))

    def test_check_errors(self):
        cfg = new_cfg()
        cfg["pumps"][1]["number"] = 1                                   # повтор номера ТРК
        self.assertError(cfg, "pump:1", "number")

        cfg = new_cfg()
        cfg["lines"][0]["pumps"][1]["addresses"]["1"] = 1               # адрес 1 уже у ТРК 1 пист. 1
        self.assertError(cfg, "line:0", "addr")

        cfg = new_cfg()
        cfg["pumps"][0]["nozzles"][0]["tank"] = 99                      # пистолет без резервуара
        self.assertError(cfg, "pump:1", "tank")

        cfg = new_cfg()
        cfg["tanks"][0]["fuel"] = ""                                    # резервуар без марки
        self.assertError(cfg, "tanks", "fuel")

        cfg = new_cfg()
        cfg["fuels"][0]["price"] = "0.00"                               # цена 0
        self.assertError(cfg, "fuel", "price")

        cfg = new_cfg()
        cfg["lines"][1]["pumps"].append({"pump": 1, "addresses": {"1": 5, "2": 6}})   # ТРК на двух линиях
        self.assertError(cfg, "line:1", "pumps")

        cfg = new_cfg()
        cfg["levelgauges"] = [{"name": "Уровнемер 1", "type": "math", "tanks": [{"tank": 1, "probe": 1}]},
                              {"name": "Уровнемер 2", "type": "math", "tanks": [{"tank": 1, "probe": 2}]}]
        self.assertError(cfg, "gauge:1", "tanks")                       # резервуар на двух уровнемерах

        cfg = new_cfg()
        cfg["payments"]["банковская карта"]["default"] = True           # два «по умолчанию»
        self.assertError(cfg, "payment:банковская карта", "default")

        cfg = new_cfg()
        del cfg["payments"]["технологический отпуск"]                   # нет тех. отпуска
        self.assertError(cfg, "payment:наличные", "tech")

    def test_check_empty_station_name(self):
        for value in ("", "   "):
            cfg = new_cfg()
            cfg["station"] = value
            self.assertError(cfg, "requisites", "station")
        errors, _w = check(new_cfg())
        self.assertEqual(errors, [])

    def test_check_gauge_probes_and_missing_tank(self):
        cfg = new_cfg()
        cfg["levelgauges"] = [{"name": "У1", "type": "math", "tanks": [{"tank": 1, "probe": 3}, {"tank": 2, "probe": 3}]}]
        self.assertError(cfg, "gauge:0", "probe")                       # один адрес зонда у двух резервуаров
        cfg["levelgauges"][0]["tanks"] = [{"tank": 99, "probe": 1}]
        self.assertError(cfg, "gauge:0", "tanks")                       # резервуара 99 нет
        cfg["levelgauges"][0]["tanks"] = [{"tank": 1, "probe": 1}, {"tank": 2, "probe": 2}]
        errors, _w = check(cfg)
        self.assertEqual([e for e in errors if e.page == "gauge:0"], [])

    def test_calibration_error(self):
        cfg = new_cfg()
        cfg["tanks"][0]["calibration"] = {"points": [[0, 0], [10, 100], [10, 200]]}
        errors, _ = check(cfg)
        e = [p for p in errors if p.field == "calibration"]
        self.assertEqual(len(e), 1)
        self.assertEqual(e[0].page, "tanks")
        self.assertIn(f"Резервуар {cfg['tanks'][0]['number']}: градуировка — ", e[0].text)

    def test_calibration_warning_not_error(self):
        cfg = new_cfg()
        cfg["tanks"][0]["calibration"] = {"points": [[h, v] for h, v in zip(
            range(0, 100, 10), [0, 20, 40, 60, 260, 280, 300, 320, 340, 360])]}
        self.assertEqual([p for p in check(cfg)[0] if p.field == "calibration"], [])

    def test_calibration_absent_or_empty(self):
        cfg = new_cfg()
        cfg["tanks"][0]["calibration"] = {"points": []}
        self.assertEqual(check(cfg)[0], [])

    def test_points_garbage(self):
        for pts in ([["a", 1]], [[1]], 5, [None]):
            cfg = new_cfg()
            cfg["tanks"][0]["calibration"] = {"points": pts}
            self.assertTrue(any(p.field == "calibration" for p in check(cfg)[0]), pts)

    def test_water_alarm_negative(self):
        for bad in (-1, "abc"):
            cfg = new_cfg()
            cfg["tanks"][0]["water_alarm_mm"] = bad
            self.assertError(cfg, "tanks", "water_alarm_mm")
        for ok in (0, 50, "12.5"):
            cfg = new_cfg()
            cfg["tanks"][0]["water_alarm_mm"] = ok
            self.assertEqual(check(cfg)[0], [])

    def test_poll_s_below_1(self):
        for bad in (0, 0.5, "abc"):
            cfg = new_cfg()
            cfg["levelgauges"] = [{"name": "У1", "type": "math", "poll_s": bad, "tanks": [{"tank": 1, "probe": 1}]}]
            self.assertError(cfg, "gauge:0", "poll_s")
        cfg["levelgauges"][0]["poll_s"] = 1
        self.assertEqual([e for e in check(cfg)[0] if e.page == "gauge:0"], [])

    def test_check_warns_pump_without_line(self):
        cfg = new_cfg()
        cfg["pumps"].append({"number": 9, "postpay": False, "nozzles": [{"number": 1, "tank": 1, "forbidden": False}]})
        errors, warns = check(cfg)
        self.assertEqual(errors, [])
        self.assertTrue(any("ТРК 9 не назначена ни на одну линию" in w for w in warns), warns)

    def test_check_keeps_price_format_warning(self):
        cfg = new_cfg()
        cfg["fuels"][0]["price"] = "170.00"                             # не помещается в формат 2.2
        errors, warns = check(cfg)
        self.assertEqual(errors, [])
        self.assertTrue(any("3.1" in w for w in warns), warns)

    def test_check_pde_address_and_price_warnings(self):
        cfg = new_cfg()
        line = cfg["lines"][0]
        line.update(protocol="pde", currency_decimals=2, pde_extended=False)
        line["pumps"] = [{"pump": 1, "side": 1}]
        cfg["fuels"][0]["price"] = "180.10"                             # больше 99,99 — нужен 1 знак цены
        cfg["lines"] = [line]
        errors, warns = check(cfg)
        self.assertEqual(errors, [])
        text = " ".join(warns)
        self.assertNotIn("сторона×10", text)                           # адрес ТРК как на колонке — без подсказок
        self.assertIn("1 знак", text)
        line["pde_extended"] = True                                     # расширенный протокол — до 9999,99
        self.assertNotIn("1 знак", " ".join(check(cfg)[1]))


class DiscountCheckTests(unittest.TestCase):
    def cfg(self, discounts, basis=None, tech=None):
        cfg = new_cfg()
        cfg["discounts"] = discounts
        if basis is not None:
            cfg["payments"]["наличные"]["discounts"] = basis
        if tech is not None:
            cfg["payments"]["технологический отпуск"]["discounts"] = tech
        return cfg

    def texts(self, cfg):
        return [p.text for p in check(cfg)[0]]

    def good(self, **kw):
        d = {"code": 1, "name": "Лояльность", "enabled": True,
             "steps": [{"fuel": "*", "from": 0, "kind": "rub", "value": 1}]}
        d.update(kw)
        return d

    def test_valid_has_no_errors(self):
        cfg = self.cfg([self.good()], basis=[1])
        self.assertEqual(check(cfg)[0], [])

    def test_duplicate_code(self):
        self.assertIn("Скидка 1: код повторяется", self.texts(self.cfg([self.good(), self.good()])))

    def test_code_not_int(self):
        cfg = self.cfg([self.good(code="x")])
        self.assertIn("Скидка «x»: код должен быть целым числом", self.texts(cfg))
        self.assertTrue(any(p.page == "discounts" for p in check(cfg)[0]))

    def test_empty_name(self):
        cfg = self.cfg([self.good(name=" ")])
        self.assertIn("Скидка 1: не задано название", self.texts(cfg))
        self.assertTrue(any(p.page == "discount:1" for p in check(cfg)[0]))

    def test_unknown_fuel(self):
        cfg = self.cfg([self.good(steps=[{"fuel": "АИ-80", "from": 0, "kind": "rub", "value": 1}])])
        self.assertIn("Скидка 1: неизвестное топливо «АИ-80»", self.texts(cfg))

    def test_broken_number(self):
        cfg = self.cfg([self.good(steps=[{"fuel": "*", "from": 0, "kind": "rub", "value": "abc"}])])
        self.assertIn("Скидка 1: Величина скидки: «abc» — не число", self.texts(cfg))

    def test_basis_unknown_code(self):
        cfg = self.cfg([self.good()], basis=[7])
        self.assertIn("Основание «наличные»: нет скидки с кодом 7", self.texts(cfg))
        self.assertTrue(any(p.page == "payment:наличные" for p in check(cfg)[0]))

    def test_basis_twice(self):
        cfg = self.cfg([self.good()], basis=[1, 1])
        self.assertIn("Основание «наличные»: скидка 1 указана дважды", self.texts(cfg))

    def test_tech_with_discounts(self):
        cfg = self.cfg([self.good()], tech=[1])
        self.assertIn("Основание «технологический отпуск»: скидки к технологическому отпуску не применяются",
                      self.texts(cfg))

    def test_broken_types_do_not_raise(self):
        self.assertTrue(self.texts(self.cfg("мусор")))
        self.assertTrue(self.texts(self.cfg([5])))
        self.assertTrue(self.texts(self.cfg([self.good()], basis="мусор")))

    def test_broken_steps_and_basis_codes(self):
        cfg = self.cfg([self.good(steps=5)])
        self.assertIn("Скидка 1: Ступени скидки заданы неверно (ожидается список)", self.texts(cfg))
        self.assertTrue(any(p.page == "discount:1" for p in check(cfg)[0]))
        cfg = self.cfg([self.good()], basis=[[1]])
        self.assertIn("Основание «наличные»: код скидки должен быть целым числом", self.texts(cfg))
        self.assertTrue(any(p.page == "payment:наличные" for p in check(cfg)[0]))
        for basis in ([None], ["1"], [1.5], [True], [{"code": 1}], 1, {"1": 1}):
            texts = self.texts(self.cfg([self.good()], basis=basis))
            self.assertTrue(any("Основание «наличные»" in t for t in texts), msg=str(basis))
        cfg = self.cfg([self.good()], basis=[[1], 1, 1])
        texts = self.texts(cfg)
        self.assertIn("Основание «наличные»: скидка 1 указана дважды", texts)
        self.assertEqual(self.texts(self.cfg(5)), ["Скидки заданы неверно (ожидается список)"])


class ExampleConfig(unittest.TestCase):
    def test_example_pde_line_survives_migrate_and_runtime(self):
        path = Path(__file__).resolve().parents[1] / "config.example.json"
        cfg, _ = migrate(json.loads(path.read_text(encoding="utf-8")))
        pde = next(ln for ln in cfg["lines"] if ln["protocol"] == "pde")
        self.assertEqual((pde["currency_decimals"], pde["pde_extended"], pde["pde_money_round"],
                          pde["pde_fuel_codes"]), (2, False, "down", {"51": 2, "52": 1}))
        self.assertEqual(pde["pumps"], [{"pump": 5, "side": 5}])
        built = next(ln for ln in runtime(cfg)["lines"] if ln["protocol"] == "pde")
        self.assertEqual([(n["addr"], n["pump"], n["number"]) for n in built["nozzles"]], [(51, 5, 1), (52, 5, 2)])
        self.assertEqual(built["pde_fuel_codes"], {"51": 2, "52": 1})
        self.assertEqual(check(cfg)[0], [])


def pde_cfg(pumps: list) -> dict:
    """Новый формат, одна линия PDE на имитаторе с ТРК 1 и 2 (по два пистолета); ТРК 3 — вне линий."""
    cfg = new_cfg()
    line = cfg["lines"][0]
    line.update(name="PDE", protocol="pde", baudrate=9600, bytesize=7, parity="E", stopbits=2, timeout=0.1,
                currency_decimals=2, pumps=pumps)
    cfg["lines"] = [line]
    return cfg


def built_addrs(cfg: dict) -> list:
    return [(n["addr"], n["pump"], n["number"]) for n in runtime(cfg)["lines"][0]["nozzles"]]


class PdeAddresses(unittest.TestCase):
    """PDE: адрес задаётся один на ТРК (сторона, как на колонке), рукав = номер пистолета."""

    def test_migrate_side_times_ten_to_sides(self):
        cfg, warns = migrate(pde_cfg([{"pump": 1, "addresses": {"1": 11, "2": 12}},
                                      {"pump": 2, "addresses": {"1": 21, "2": 22}}]))
        self.assertEqual(warns, [])
        self.assertEqual(cfg["lines"][0]["pumps"], [{"pump": 1, "side": 1}, {"pump": 2, "side": 2}])
        self.assertEqual(built_addrs(cfg), [(11, 1, 1), (12, 1, 2), (21, 2, 1), (22, 2, 2)])
        again, warns2 = migrate(cfg)                                    # повторно — без изменений
        self.assertEqual((again, warns2), (cfg, []))

    def test_migrate_legacy_pde_line(self):
        old = {"station": "АЗС", "lines": [{"name": "PDE", "protocol": "pde", "port": "COM5", "nozzles": [
            {"addr": a, "pump": p, "number": n, "fuel": "АИ-92", "price": "58.90"}
            for a, p, n in ((11, 1, 1), (12, 1, 2), (21, 2, 1), (22, 2, 2))]}]}
        cfg, warns = migrate(old)
        self.assertEqual(cfg["lines"][0]["pumps"], [{"pump": 1, "side": 1}, {"pump": 2, "side": 2}])
        self.assertFalse([w for w in warns if "PDE" in w or "сторон" in w], warns)
        self.assertEqual(built_addrs(cfg), [(11, 1, 1), (12, 1, 2), (21, 2, 1), (22, 2, 2)])

    def test_migrate_wrong_addresses_warn(self):
        # ошибка пользователя: у ТРК 2 вписаны 13, 14 вместо 21, 22
        cfg, warns = migrate(pde_cfg([{"pump": 1, "addresses": {"1": 11, "2": 12}},
                                      {"pump": 2, "addresses": {"1": 13, "2": 14}}]))
        # сторона 1 уже у ТРК 1: адрес ТРК 2 не угадывается — иначе дозы ТРК 2 ушли бы на колонку ТРК 1
        self.assertEqual(cfg["lines"][0]["pumps"], [{"pump": 1, "side": 1}, {"pump": 2}])
        text = " ".join(warns)
        self.assertIn("ТРК 2", text)
        self.assertIn("13", text)
        self.assertIn("адрес ТРК не определён — укажите адрес, как на колонке", text)
        self.assertNotIn("ТРК 1:", text)
        self.assertEqual(built_addrs(cfg), [(11, 1, 1), (12, 1, 2)])     # ТРК 2 не собирается
        errors = check(cfg)[0]
        self.assertTrue(any("ТРК 2 нет адреса ТРК" in e.text for e in errors), errors)
        st = Station(cfg, _journal())                                   # программа стартует без двойных адресов
        addrs = [(id(n.line), n.addr) for n in st.nozzles]
        self.assertEqual(len(addrs), len(set(addrs)))
        self.assertEqual([(n.pump, n.addr) for n in st.nozzles], [(1, 11), (1, 12)])

    def test_migrate_small_addresses_leave_side_unset(self):
        # линия переключена с Топаза: адреса 1, 2 — сторона 0 не сохраняется
        cfg, warns = migrate(pde_cfg([{"pump": 1, "addresses": {"1": 1, "2": 2}}]))
        self.assertEqual(cfg["lines"][0]["pumps"], [{"pump": 1}])
        self.assertTrue(any("не определён" in w for w in warns), warns)
        self.assertEqual(built_addrs(cfg), [])

    def test_side_must_be_int_1_to_50(self):
        for bad in ("2", 0, 51, True, 2.0):
            cfg = pde_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": bad}])
            self.assertEqual([p for _a, p, _n in built_addrs(cfg)], [1, 1], bad)  # runtime ТРК 2 не собирает
            errors = check(cfg)[0]
            self.assertTrue(any("ТРК 2 нет адреса ТРК" in e.text for e in errors), (bad, errors))
        self.assertEqual(check(pde_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 50}]))[0], [])

    def test_codes_without_nozzle_warn(self):
        cfg = pde_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 2}])
        cfg["lines"][0]["pde_fuel_codes"] = {"11": 2, "13": 1}
        errors, warns = check(cfg)
        self.assertEqual(errors, [])
        self.assertTrue(any("13" in w and "P24" in w for w in warns), warns)
        self.assertFalse(any("«11»" in w or " 11 " in w for w in warns if "P24" in w), warns)

    def test_migrate_mixed_sides_warn_first_nozzle(self):
        cfg, warns = migrate(pde_cfg([{"pump": 1, "addresses": {"1": 31, "2": 42}}]))
        self.assertEqual(cfg["lines"][0]["pumps"], [{"pump": 1, "side": 3}])
        self.assertTrue(any("ТРК 1" in w and "3" in w for w in warns), warns)

    def test_other_protocols_keep_addresses(self):
        cfg, warns = migrate(new_cfg())
        self.assertEqual(cfg["lines"][0]["pumps"][0], {"pump": 1, "addresses": {"1": 1, "2": 2}})
        self.assertEqual(warns, [])

    def test_check_side_unique_and_hose_limit(self):
        self.assertEqual(check(pde_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 2}]))[0], [])
        errors = check(pde_cfg([{"pump": 1, "side": 2}, {"pump": 2, "side": 2}]))[0]
        self.assertTrue(any("адрес ТРК 2" in e.text and e.page == "line:0" for e in errors), errors)
        errors = check(pde_cfg([{"pump": 1}, {"pump": 2, "side": 0}]))[0]
        self.assertEqual(len([e for e in errors if "адрес" in e.text]), 2, errors)
        cfg = pde_cfg([{"pump": 1, "side": 1}, {"pump": 2, "side": 2}])
        cfg["pumps"][0]["nozzles"].append({"number": 10, "tank": 1, "forbidden": False})
        errors = check(cfg)[0]
        self.assertTrue(any("пист. 10" in e.text and "9" in e.text for e in errors), errors)


class StationNewFormat(unittest.TestCase):
    def test_station_accepts_new_format(self):
        old = Station(default_config(), _journal())
        new = Station(new_cfg(), _journal())
        key = lambda st: [(ln.name, [(n.addr, n.pump, n.number, n.fuel, n.price) for n in ln.nozzles])  # noqa: E731
                          for ln in st.lines]
        self.assertEqual(key(new), key(old))
        self.assertEqual(new.pumps(), old.pumps())

    def test_forbidden_nozzle_rejected_but_polled(self):
        cfg = new_cfg()
        cfg["pumps"][0]["nozzles"][1]["forbidden"] = True               # ТРК 1 пист. 2
        cfg["workstation"] = {"start_mode": "auto"}
        st = Station(cfg, _journal(), clock=lambda: 0.0)
        nz = st.find(1, 2)
        self.assertTrue(nz.forbidden)
        self.assertFalse(st.find(1, 1).forbidden)
        for line in st.lines:
            line.open()
        st.poll_once()
        self.assertNotEqual(nz.status.state, State.OFFLINE)             # опрос идёт
        with self.assertRaises(Rejected) as e:
            st.preset(nz, PresetKind.VOLUME, Decimal("10"))
        self.assertIn("запрещён", str(e.exception))
        self.assertIsNone(nz.order)
        with self.assertRaises(Rejected) as e:                          # и разрешение дозы с пульта ТРК
            st.authorize_bmu(nz)
        self.assertIn("запрещён", str(e.exception))


class EntryPoints(unittest.TestCase):
    def _menu(self, raw: dict, warnings=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            loaded = load_config(path)
        qapp()
        cfg, warns = migrate(loaded)
        st = Station(runtime(cfg), _journal())
        menu = MainMenu(st, cfg, st.journal, Path(tmp) / "config.json", warnings=warnings or warns)
        self.addCleanup(menu.gauges.stop)
        self.addCleanup(menu.close)
        return menu, st

    def test_mainmenu_runs_new_format_config(self):
        menu, st = self._menu(new_cfg())
        self.assertIn("fuels", menu.config)
        self.assertNotIn("nozzles", menu.config["lines"][0])           # сырой конфиг — без сборки
        old = Station(default_config(), _journal())
        self.assertEqual(st.pumps(), old.pumps())
        menu._show_workstation()
        self.addCleanup(close_ws, menu.workstation)
        self.assertTrue(menu.workstation.config["lines"][0]["nozzles"])
        self.assertIn("tank", menu.workstation.config["lines"][0]["nozzles"][0])

    def test_migrate_warnings_go_to_board_not_dialog(self):
        menu, _ = self._menu(user_like_config())
        menu._show_workstation()
        self.addCleanup(close_ws, menu.workstation)
        hist = menu.workstation.board.history()
        self.assertTrue(any(m.key == "config" and "разные цены" in m.text for m in hist), hist)



class NullBasisCheckTests(unittest.TestCase):
    def test_null_basis_does_not_crash(self):
        cfg = new_cfg()
        cfg["payments"]["пусто"] = None
        texts = [p.text for p in check(cfg)[0]]
        self.assertFalse(any("скидк" in t for t in texts), texts)


if __name__ == "__main__":
    unittest.main()
