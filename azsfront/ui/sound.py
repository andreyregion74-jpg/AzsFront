"""Короткий звуковой сигнал оператору (снят пистолет). Без блокировки окна: звук идёт в отдельном потоке."""

from __future__ import annotations

import threading

FREQ_HZ = 1200
LENGTH_MS = 150

_busy = threading.Lock()


def _silent() -> bool:
    """Без экрана (тесты, offscreen) — тишина."""
    try:
        from PySide6.QtGui import QGuiApplication
        app = QGuiApplication.instance()
        return app is None or app.platformName() in ("offscreen", "minimal")
    except Exception:  # noqa: BLE001
        return True


def _play() -> None:
    try:
        try:
            import winsound
            winsound.Beep(FREQ_HZ, LENGTH_MS)
        except ImportError:                             # не Windows — системный сигнал Qt
            from PySide6.QtWidgets import QApplication
            QApplication.beep()
    except Exception:  # noqa: BLE001 — нет звуковой карты и т. п.: сигнал не обязателен
        pass
    finally:
        _busy.release()


def beep() -> bool:
    """Один короткий сигнал. Предыдущий ещё звучит (несколько пистолетов подряд) — этот пропускается.
    Возвращает True, если сигнал запущен."""
    if _silent() or not _busy.acquire(blocking=False):
        return False
    threading.Thread(target=_play, name="beep", daemon=True).start()
    return True
