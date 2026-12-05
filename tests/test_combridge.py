"""Посредник к COM-драйверу Посцентра: настоящий 32-битный PowerShell и Addin.DrvFR, но БЕЗ подключения к кассе —
только свойства и MethodSupported."""

import os
import time
import unittest
import winreg
from pathlib import Path

from azsfront.kassa.combridge import DEFAULT_POWERSHELL, ComBridge
from azsfront.kassa.model import KassaError

SLOW = str(Path(__file__).resolve().parent / "data" / "slow_bridge.ps1")


def _driver_registered() -> bool:
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Addin.DrvFR\CLSID"))
        return True
    except OSError:
        return False


HAVE_PS32 = os.path.exists(DEFAULT_POWERSHELL)
HAVE_DRIVER = HAVE_PS32 and _driver_registered()


@unittest.skipUnless(HAVE_DRIVER, "нет 32-битного PowerShell или драйвера Addin.DrvFR")
class RealDriverTest(unittest.TestCase):
    def setUp(self):
        self.b = ComBridge(timeout=20)
        self.b.start()

    def tearDown(self):
        self.b.stop()

    def test_property_roundtrip(self):
        r = self.b.call(set={"Password": 30}, get=["Password"])
        self.assertIsNone(r.error)
        self.assertIsNone(r.rc)
        self.assertEqual(r.values["Password"], 30)

    def test_cyrillic_both_ways(self):
        r = self.b.call(set={"StringForPrinting": "АИ-92 Иванов И. И."}, get=["StringForPrinting"])
        self.assertEqual(r.values["StringForPrinting"], "АИ-92 Иванов И. И.")

    def test_method_supported(self):
        r = self.b.call("MethodSupported", set={"MethodName": "FNOperation"})
        self.assertIsNone(r.error)
        self.assertIn(r.rc, (True, 1, -1))           # WordBool «истина»

    def test_unknown_method_error(self):
        r = self.b.call("NoSuchMethod")
        self.assertTrue(r.error)
        r2 = self.b.call(get=["Password"])               # посредник жив после ошибки
        self.assertIsNone(r2.error)

    def test_killed_process_restarts(self):
        self.b._proc.kill()
        self.b._proc.wait()
        r = self.b.call(set={"Password": 31}, get=["Password"])
        self.assertEqual(r.values["Password"], 31)

    def test_stop(self):
        self.b.stop()
        self.assertFalse(self.b.alive)
        self.b.stop()


@unittest.skipUnless(HAVE_PS32, "нет 32-битного PowerShell")
class TimeoutTest(unittest.TestCase):
    def test_timeout_and_restart(self):
        b = ComBridge(script=SLOW, timeout=0.5)
        try:
            b.start()
            t = time.monotonic()
            with self.assertRaises(KassaError) as cm:
                b.call(get=["X"])
            self.assertEqual(cm.exception.code, "offline")
            self.assertLess(time.monotonic() - t, 2.5)          # таймаут 0,5 с сработал раньше ответа (3 с)
            self.assertFalse(b.alive)                       # зависший процесс убит
            b.timeout = 10                                   # новый процесс: первый ответ через 3 с
            r = b.call(get=["X"])
            self.assertIsNone(r.error)
        finally:
            b.stop()

    def test_missing_script_is_offline(self):
        b = ComBridge(script=str(Path(SLOW).with_name("нет_такого.ps1")), timeout=5)
        with self.assertRaises(KassaError) as cm:
            b.call(get=["X"])
        self.assertEqual(cm.exception.code, "offline")
        b.stop()



@unittest.skipUnless(HAVE_DRIVER, "нет 32-битного PowerShell или драйвера Addin.DrvFR")
class GenerationTest(unittest.TestCase):
    def test_generation_grows_on_restart(self):
        b = ComBridge(timeout=20)
        try:
            self.assertEqual(b.generation, 0)
            b.start()
            self.assertEqual(b.generation, 1)
            b._proc.kill()
            b._proc.wait()
            b.call(get=["Password"])
            self.assertEqual(b.generation, 2)
        finally:
            b.stop()

if __name__ == "__main__":
    unittest.main()
