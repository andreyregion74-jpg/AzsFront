"""Запуск: python -m azsfront   (рабочее место оператора; --demo — на имитаторах, без config.json)."""

import os
import sys

from .appdir import ROOT
from .ui.mainmenu import main

if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        os.chdir(ROOT)          # относительные пути настроек (data/…) — от папки с exe, а не от ярлыка
    main()
