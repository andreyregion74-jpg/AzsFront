"""Точка входа для сборки exe (PyInstaller): запускает `azsfront.__main__` как пакет."""

import runpy

runpy.run_module("azsfront", run_name="__main__", alter_sys=True)
