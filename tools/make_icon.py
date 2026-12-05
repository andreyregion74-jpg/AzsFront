"""Значок программы: капля-уровень со шкалой и стрелкой (вариант «20б»), фон прозрачный.

python tools/make_icon.py — пишет azsfront/ui/azsfront.svg и azsfront/ui/azsfront.ico (16…256, PNG внутри ICO).
Для 16 и 24 пикселей — упрощённый рисунок (без делений шкалы, линии толще), иначе мелкое сливается."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "azsfront" / "ui"
SIZES = (16, 24, 32, 48, 64, 128, 256)
TEAL, GOLD = "#128a95", "#e09a1c"
DROP = "M25 6 C25 6 8 27 8 39 a17 17 0 0 0 34 0 C42 27 25 6 25 6 Z"
LEVEL = "M8 39 a17 17 0 0 0 34 0 Z"      # топливо — нижняя половина капли (clipPath Qt не рисует)


def svg(small: bool = False) -> str:
    stroke = 6 if small else 4.5
    ticks = "" if small else "".join(
        f'<line x1="47" y1="{y}" x2="53" y2="{y}" stroke="{TEAL}" stroke-width="3" stroke-linecap="round"/>'
        for y in (22, 30, 48, 56))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            f'<path d="{LEVEL}" fill="{TEAL}"/>'
            f'<path d="{DROP}" fill="none" stroke="{TEAL}" stroke-width="{stroke}" stroke-linejoin="round"/>'
            f'{ticks}<polygon points="{"44,39 60,31 60,47" if small else "45,39 59,32 59,46"}" fill="{GOLD}"/></svg>')


def render_png(text: str, size: int) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(text.encode())).render(p)
    p.end()
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def ico(pngs: dict[int, bytes]) -> bytes:
    """ICO из PNG-картинок (Windows Vista и новее читает PNG внутри ICO)."""
    head = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, data = b"", b""
    for size, png in pngs.items():
        b = size if size < 256 else 0
        entries += struct.pack("<BBBBHHII", b, b, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    return head + entries + data


def main() -> None:
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])  # noqa: F841 — нужен для QImage/QSvg
    (OUT_DIR / "azsfront.svg").write_text(svg(), encoding="utf-8")
    pngs = {s: render_png(svg(small=s <= 24), s) for s in SIZES}
    (OUT_DIR / "azsfront.ico").write_bytes(ico(pngs))
    print(OUT_DIR / "azsfront.ico")


if __name__ == "__main__":
    main()
