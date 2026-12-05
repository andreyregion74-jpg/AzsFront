"""Общий QApplication для тестов и удаление окон после каждого теста.

Зачем удалять: окно, у которого сигнал подключён к lambda с `self` (`btn.clicked.connect(lambda: self...)`),
попадает в цикл ссылок. Когда тест кончился и такой цикл собирает сборщик мусора, PySide6 (6.12, Python 3.14)
освобождает Python-обёртку, а C++-окно остаётся жить — и на выходе интерпретатора процесс падает
(Segmentation fault / код 127/139) уже после «OK». Если окно удалить явно, пока тест его ещё держит, падения нет.
"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def _top_level() -> dict[int, object]:
    """Окна верхнего уровня, которыми владеет Python (созданы без родителя), по адресу C++-объекта."""
    if QApplication.instance() is None:
        return {}
    return {shiboken6.getCppPointer(w)[0]: w for w in QApplication.topLevelWidgets()
            if shiboken6.isValid(w) and shiboken6.ownedByPython(w)}


def delete_new_top_level_widgets(before: set[int]) -> None:
    """Удалить окна, появившиеся после снимка `before`; общие окна модуля и setUpClass не трогать.

    Затем выполнить отложенные удаления (`deleteLater`, закрытые окна с WA_DeleteOnClose): тесты редко крутят цикл
    событий, и без этого к середине прогона копились сотни окон и ~150 тыс. элементов — смена темы на всё
    приложение шла десятки минут, весь прогон замедлялся."""
    for ptr, w in _top_level().items():
        if ptr not in before and shiboken6.isValid(w):
            shiboken6.delete(w)
    if QApplication.instance() is not None:
        from PySide6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _install() -> None:
    """Один раз на процесс: после каждого теста удалять его окна (модуль может импортироваться под двумя именами)."""
    if getattr(unittest.TestCase.run, "_qt_cleanup", False):
        return
    run = unittest.TestCase.run

    def run_and_delete_widgets(self, result=None):
        before = set(_top_level())
        try:
            return run(self, result)
        finally:
            delete_new_top_level_widgets(before)

    run_and_delete_widgets._qt_cleanup = True
    unittest.TestCase.run = run_and_delete_widgets


def qapp() -> QApplication:
    """QApplication тестов (создать, если ещё нет) и подчистка окон после каждого теста."""
    app = QApplication.instance() or QApplication([])
    _install()
    _no_modal_no_control()
    return app


def _no_modal_no_control() -> None:
    """«Управление невозможно — откройте смену» в тестах — без модального окна (иначе прогон висит)."""
    from azsfront.ui import mainmenu
    if not getattr(mainmenu.MainMenu, "_test_no_control", False):
        mainmenu.MainMenu.no_control = staticmethod(lambda parent: None)
        mainmenu.MainMenu._test_no_control = True
