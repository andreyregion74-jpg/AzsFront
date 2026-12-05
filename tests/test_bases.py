"""Основания оплаты и настройки рабочего места."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.bases import cashless_names, default_basis, load_bases, tech_basis, ws_settings  # noqa: E402
from azsfront.stationcfg import migrate  # noqa: E402
from azsfront.controller import default_config  # noqa: E402


class BasesTest(unittest.TestCase):
    def test_basis_postpay_and_kind(self):
        bases = load_bases({"payments": {"наличные": {}, "карта": {"kind": "cashless", "postpay": True},
                                         "тех": {"tech": True, "postpay": True}}})
        self.assertEqual([(b.postpay, b.kind) for b in bases[:2]], [(False, "cash"), (True, "cashless")])
        self.assertIs(bases[2].postpay, False)
        self.assertIs(load_bases({"payments": {"наличные": {}}})[1].postpay, False)
        cfg = migrate(default_config())[0]
        self.assertEqual(cashless_names(load_bases(cfg)), {"банковская карта"})

    def test_tech_added_when_missing(self):
        bases = load_bases({"payments": {"наличные": {}}})
        self.assertEqual(len(bases), 2)
        self.assertTrue(bases[1].tech)
        self.assertEqual(bases[1].short, "ТЕХ")
        self.assertIs(tech_basis(bases), bases[1])

    def test_default_first_if_none_marked(self):
        bases = load_bases({"payments": {"наличные": {}, "банковская карта": {}}})
        self.assertEqual(default_basis(bases).name, "наличные")
        self.assertEqual(bases[0].short, "НАЛ")

    def test_explicit_default_and_short(self):
        bases = load_bases({"payments": {"наличные": {}, "банковская карта": {"default": True, "short": "Б/Н"}}})
        b = default_basis(bases)
        self.assertEqual(b.name, "банковская карта")
        self.assertEqual(b.short, "Б/Н")

    def test_old_config_close_confirm_kept(self):
        bases = load_bases({"payments": {"наличные": {"close_confirm": "always"}}})
        self.assertEqual(bases[0].close_confirm, "always")

    def test_ws_settings_override(self):
        s = ws_settings({"workstation": {"stale_minutes": 5}})
        self.assertEqual(s["stale_minutes"], 5)
        self.assertEqual(s["start_mode"], "confirm")


if __name__ == "__main__":
    unittest.main()
