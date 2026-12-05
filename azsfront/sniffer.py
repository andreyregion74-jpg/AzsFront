"""Прослушка линии: пишет всё, что приходит в COM-порт, пачками по паузам — для разбора неизвестных протоколов
(PDE и др.). Ничего не отвечает (или отвечает по простым правилам из --reply, для опытов).

    python -m azsfront.sniffer --port COM6 --baud 9600 --bytes 8 --parity N --stop 1 --log data/sniff_pde.log
    --reply "05=06"  — на пачку, начинающуюся с hex 05, ответить hex 06 (несколько правил через ';')
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime


def show(b: bytes) -> str:
    hx = " ".join(f"{x:02X}" for x in b)
    asc = "".join(chr(x) if 32 <= x < 127 else "." for x in b)
    return f"{hx}   |{asc}|"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="sniffer")
    p.add_argument("--port", required=True)
    p.add_argument("--baud", type=int, default=9600)
    p.add_argument("--bytes", type=int, default=8)
    p.add_argument("--parity", default="N", choices=list("NEOMS"))
    p.add_argument("--stop", type=float, default=1)
    p.add_argument("--gap", type=float, default=0.005, help="пауза (с), разделяющая пачки")
    p.add_argument("--log")
    p.add_argument("--reply", default="", help='правила "hexпрефикс=hexответ;..."')
    a = p.parse_args()
    import serial
    rules = []
    for r in filter(None, a.reply.split(";")):
        k, v = r.split("=")
        rules.append((bytes.fromhex(k), bytes.fromhex(v)))
    port = serial.Serial(a.port, a.baud, bytesize=a.bytes, parity=a.parity, stopbits=a.stop, timeout=a.gap)
    log = open(a.log, "a", encoding="utf-8", buffering=1) if a.log else None
    head = f"== прослушка {a.port} {a.baud} {a.bytes}{a.parity}{a.stop:g}, ответы: {rules or 'нет'}"
    print(head)
    if log:
        log.write(head + "\n")
    buf, t0 = b"", None
    try:
        while True:
            d = port.read(256)
            if d:
                if not buf:
                    t0 = datetime.now()
                buf += d
                continue
            if buf:
                line = f"{t0:%H:%M:%S.%f}"[:-3] + f"  <- {show(buf)}"
                for k, v in rules:
                    if buf.startswith(k):
                        port.write(v)
                        line += f"\n{'':14}-> {show(v)}"
                        break
                print(line)
                if log:
                    log.write(line + "\n")
                buf = b""
            else:
                time.sleep(0.001)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
