"""Проверка с настоящим запуском: программа (--demo) на экране, размер окна меню до «Управления», «Смены» и после
возврата. python tools/run_menu_size.py — печатает размеры; код выхода 3, если окно меню изменилось."""
import sys
import traceback

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from azsfront.ui import mainmenu

log = []


result = [0]


def out(code):
    """Напечатать замеры и закрыть программу обычным путём (станция останавливает опрос, порты закрываются)."""
    print("\n".join(log), flush=True)
    result[0] = code
    try:
        menu().close()
    except StopIteration:
        QApplication.instance().exit(code)


def menu():
    return next(w for w in QApplication.topLevelWidgets() if isinstance(w, mainmenu.MainMenu) and w.isVisible())


sizes = {}


def geo(tag):
    m = menu()
    g = m.geometry()
    if not m.isMaximized():
        sizes[tag] = (g.getRect(), m.minimumSizeHint().toTuple())
    log.append(f"{tag}: {g.width()}x{g.height()} at {g.x()},{g.y()} max={m.isMaximized()} "
               f"min={m.minimumSizeHint().width()}x{m.minimumSizeHint().height()} "
               f"stack_min={m.stack.minimumSizeHint().width()}x{m.stack.minimumSizeHint().height()}")


def tops(tag):
    log.append(tag + ": " + ", ".join(f"{type(w).__name__}:{w.windowTitle()}" for w in QApplication.topLevelWidgets()
                                      if w.isVisible()))


steps = [lambda: tops("окна"),
         lambda: geo("старт"),
         lambda: menu().buttons["Управление"].click(),
         lambda: geo("управление"),
         lambda: menu().workstation.exit_requested.emit(),
         lambda: geo("после выхода"),
         lambda: menu().buttons["Смена"].click(),
         lambda: menu().back_to_menu(),
         lambda: geo("после смены"),
         lambda: menu().buttons["Управление"].click(),
         lambda: menu().workstation.exit_requested.emit(),
         lambda: geo("второй выход"),
         lambda: out(0 if len(set(sizes.values())) == 1 else 3)]


def safe(f, i):
    def run():
        try:
            f()
        except Exception:
            log.append(f"шаг {i}: " + traceback.format_exc())
            out(1)
    return run


_show = mainmenu.MainMenu.show


def show(self):                     # шаги — когда приложение и меню уже есть (таймеры до QApplication не работают)
    _show(self)
    for i, f in enumerate(steps):
        QTimer.singleShot(1500 + i * 1200, safe(f, i))
    QTimer.singleShot(40000, lambda: (log.append("ТАЙМАУТ"), out(2)))


mainmenu.MainMenu.show = show
try:
    mainmenu.main(["--demo"])
except SystemExit:
    pass
sys.exit(result[0])
