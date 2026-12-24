"""Состояние связи устройств для «Параметры системы → Устройства»: линии ТРК (порт открыт / нет такого порта / занят
другой программой, колонки отвечают или нет), уровнемеры, касса. Без Qt: читает уже работающие станцию и службы."""

from __future__ import annotations

from dataclasses import dataclass

from .protocols.common import State

OK, WARN, BAD, OFF = "ok", "warn", "bad", "off"


@dataclass(frozen=True)
class Link:
    level: str          # ok | warn | bad | off
    text: str


def port_problem(error: str, port: str = "") -> str:
    """Понятная причина, почему порт не открылся (по тексту исключения pyserial / сокета)."""
    low = error.lower()
    if "filenotfound" in low or "не удается найти" in low or "cannot find" in low or "no such file" in low:
        return f"нет порта {port} в системе".replace("  ", " ")
    if "permissionerror" in low or "отказано в доступе" in low or "access is denied" in low or "access denied" in low:
        return f"порт {port} занят другой программой".replace("  ", " ")
    if "refused" in low or "timed out" in low or "unreachable" in low or "10061" in low or "10060" in low:
        return f"нет связи с {port}: {error}"
    return f"порт {port} недоступен: {error}".replace("  ", " ")


def line_link(line) -> Link:
    """Линия станции (`controller.Line`): открыт ли порт и отвечают ли пистолеты."""
    port = getattr(line.s, "port", "")
    if not line.connected:
        if line.error:
            return Link(BAD, port_problem(line.error, port))
        return Link(OFF, "порт ещё не открыт")
    if not line.nozzles:
        return Link(WARN, "порт открыт, пистолетов на линии нет")
    silent = sorted({nz.pump for nz in line.nozzles if nz.status.state == State.OFFLINE})
    pumps = sorted({nz.pump for nz in line.nozzles})
    if not silent:
        return Link(OK, "связь есть")
    if silent == pumps:
        return Link(BAD, "порт открыт, колонки не отвечают")
    return Link(WARN, "нет ответа: " + ", ".join(f"ТРК {p}" for p in silent))


def gauge_link(service, gauge) -> Link:
    readings = service.readings() if service is not None else {}
    mine = [readings[n] for n in getattr(gauge, "tanks", []) if n in readings]
    if not mine:
        return Link(OFF, "ещё не опрошен")
    bad = [r for r in mine if not r.ok]
    if not bad:
        return Link(OK, "связь есть")
    return Link(BAD, bad[0].text or "нет связи")


def kassa_link(service) -> Link:
    if service is None:
        return Link(OFF, "не подключена")
    from .kassa.emul import is_emulator
    emul = is_emulator(service.kassa)
    st = service.last_status
    if st is None:
        return Link(OFF, "ещё не опрошена")
    if not st.online:
        err = getattr(service, "last_error", None)
        return Link(BAD, f"не отвечает: {err}" if err else "не отвечает")
    text = "связь есть" + (f", {st.model}" if st.model else "") + (f" № {st.serial}" if st.serial else "")
    return Link(WARN if emul else OK, ("ЭМУЛЯТОР — " if emul else "") + text)


def cashin_link(service) -> Link:
    if service is None:
        return Link(OFF, "не применено — сохраните настройки")
    st = service.status()
    prefix = "ЭМУЛЯТОР — " if service.emulator is not None else ""
    if not st.online:
        return Link(BAD if service.last_error else OFF, prefix + st.text)
    text = prefix + "связь есть" + (f", {st.model}" if st.model else "") + (f" № {st.serial}" if st.serial else "")
    missing = service.missing()
    if missing:
        text += f"; нет в приёмнике: {', '.join(str(m) for m in missing)} ₽ — вероятно, старая прошивка"
    if not st.ready:
        return Link(WARN, f"{text}; {st.text}")
    return Link(WARN if prefix or missing else OK, f"{text}; в кассете {st.cassette}")


def statuses(station, gauges=None, kassa=None, cashin=None) -> dict:
    """{("line", имя, порт): Link, ("gauge", имя): Link, "kassa": Link, "cashin": Link} — по работающим устройствам
    (применённый конфиг; у линии в ключе и порт — поменянный, но не сохранённый порт с ним не совпадёт)."""
    out: dict = {}
    for line in getattr(station, "lines", []) or []:
        out[("line", line.name, getattr(line.s, "port", ""))] = line_link(line)
    for g in getattr(gauges, "gauges", []) or []:
        out[("gauge", g.name)] = gauge_link(gauges, g)
    out["kassa"] = kassa_link(kassa)
    out["cashin"] = cashin_link(cashin)
    return out


def config_line_link(found: dict, line_cfg: dict, ports: list[str]) -> Link:
    """Состояние линии из настроек: работающая линия с тем же именем и портом — её связь; иначе — есть ли порт."""
    port = str(line_cfg.get("port", ""))
    link = found.get(("line", line_cfg.get("name", ""), port))
    if link is not None:
        return link
    if port.upper().startswith("COM") and port.upper() not in {p.upper() for p in ports}:
        return Link(BAD, f"нет порта {port} в системе")
    return Link(OFF, "не применено — сохраните настройки")
