"""«Проверка связи» и «Поиск оборудования» кассы из настроек (без Qt).

Работающая касса держит порт: если настройки на странице те же, что у неё, проверка идёт через её службу; иначе —
отдельным драйвером по настройкам со страницы (открыть → состояние → закрыть)."""

from __future__ import annotations

import json
import threading
from typing import Callable

from .base import make_kassa
from .model import KassaError, KassaStatus


def _same(a: dict | None, b: dict | None) -> bool:
    dump = lambda d: json.dumps(d or {}, ensure_ascii=False, sort_keys=True, default=str)  # noqa: E731
    return dump(a) == dump(b)


def status_text(st: KassaStatus) -> str:
    parts = ["Связь есть"]
    if st.model:
        parts.append(st.model)
    if st.serial:
        parts.append(f"№ {st.serial}")
    parts.append(f"смена {st.shift_no} открыта" if st.shift_open else "смена закрыта")
    if not st.paper:
        parts.append("НЕТ БУМАГИ")
    if st.fn_full:
        parts.append("ФН заполнен")
    return ", ".join(parts)


def check(kassa_cfg: dict, running=None, running_cfg: dict | None = None, timeout: float = 25.0,
          factory: Callable = make_kassa) -> tuple[bool, str]:
    """(есть связь, текст). `running` — служба работающей кассы (`KassaService`), `running_cfg` — её раздел `kassa`."""
    if running is not None and _same(kassa_cfg, running_cfg):
        box: dict = {}
        done = threading.Event()

        def finished(res, err):
            box.update(res=res, err=err)
            done.set()

        running.submit("Проверка связи", lambda k: k.status(), finished)
        if not done.wait(timeout):
            return False, "Касса не ответила вовремя"
        if box.get("err") is not None:
            return False, f"Нет связи: {box['err']}"
        return True, status_text(box["res"])
    try:
        kassa = factory(kassa_cfg)
    except (ValueError, KeyError) as e:
        return False, f"Настройки кассы: {e}"
    if kassa is None:
        return False, "Касса не выбрана"
    try:
        kassa.open()
        return True, status_text(kassa.status())
    except KassaError as e:
        hint = " — порт, возможно, занят работающей кассой: сохраните настройки" if running is not None else ""
        return False, f"Нет связи: {e}{hint}"
    except Exception as e:  # noqa: BLE001 — чужое исключение драйвера
        return False, f"Нет связи: {type(e).__name__}: {e}"
    finally:
        try:
            kassa.close()
        except Exception:  # noqa: BLE001
            pass


def search(kassa_cfg: dict, ports: list[int], busy: dict[int, str] | None = None, progress=None,
           factory: Callable = make_kassa) -> tuple[dict | None, str]:
    """Перебор портов и скоростей (драйвер Посцентр). (новые параметры драйвера | None, текст результата).
    `busy` — порты, занятые этой программой (линии ТРК, работающая касса): их не трогаем."""
    driver = (kassa_cfg or {}).get("driver")
    if driver != "poscenter":
        return None, "Поиск оборудования есть только у драйвера Посцентр (Штрих)"
    busy = busy or {}
    free = [p for p in ports if p not in busy]
    skipped = [f"COM{p} ({busy[p]})" for p in ports if p in busy]
    if not free:
        return None, "Свободных COM-портов нет" + (f"; заняты: {', '.join(skipped)}" if skipped else "")
    try:
        kassa = factory(kassa_cfg)
    except (ValueError, KeyError) as e:
        return None, f"Настройки кассы: {e}"
    try:
        found = kassa.search(free, progress=progress)
    except Exception as e:  # noqa: BLE001
        return None, f"Поиск прерван: {type(e).__name__}: {e}"
    finally:
        try:
            kassa.close()
        except Exception:  # noqa: BLE001
            pass
    note = f" Пропущены: {', '.join(skipped)}." if skipped else ""
    if found is None:
        return None, f"Касса не найдена на {', '.join(f'COM{p}' for p in free)}.{note}"
    port, baud = found
    params = {**(kassa_cfg.get("poscenter") or {}), "connection": "com", "com_port": port, "baudrate": baud}
    return params, f"Найдена касса: COM{port}, {baud} бит/с.{note}"
