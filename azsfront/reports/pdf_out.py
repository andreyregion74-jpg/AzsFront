"""Печать HTML-отчёта в PDF и на принтер (Qt)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QFont, QPageLayout, QPageSize, QPdfWriter, QTextDocument
from PySide6.QtPrintSupport import QPrintDialog, QPrinter


def _printer(landscape: bool = False) -> QPrinter:
    """Принтер A4, книжный или альбомный — только для печати (в Windows создаётся секунды: перебор принтеров)."""
    printer = QPrinter(QPrinter.HighResolution)
    printer.setPageSize(QPageSize(QPageSize.A4))
    printer.setPageOrientation(QPageLayout.Landscape if landscape else QPageLayout.Portrait)
    return printer


def _write(html: str, device, landscape: bool) -> None:
    """PDF A4 через QPdfWriter (без принтеров, мгновенно; поля и вёрстка — как у принтера в режиме PDF)."""
    w = QPdfWriter(device)
    w.setResolution(1200)
    w.setPageSize(QPageSize(QPageSize.A4))
    w.setPageOrientation(QPageLayout.Landscape if landscape else QPageLayout.Portrait)
    text_document(html).print_(w)
    del w                                    # файл/буфер дописан при разрушении писателя


def pdf_bytes(html: str, landscape: bool = False) -> bytes:
    """PDF в памяти — для предпросмотра листами (`ui/pagepreview.py`); те же листы, что у `save_pdf`."""
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    _write(html, buf, landscape)
    buf.close()
    return bytes(data)


def text_document(html: str) -> QTextDocument:
    """Документ для печати; шрифт по умолчанию в пунктах (пиксельный шрифт приложения на 1200 dpi даёт крошечный текст)."""
    doc = QTextDocument()
    doc.setDefaultFont(QFont("Segoe UI", 9))
    doc.setHtml(html)
    return doc


def save_pdf(html: str, path: Path, landscape: bool = False) -> None:
    """Записать HTML в PDF (A4); создаёт папку. Файл не записан — `OSError`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)             # занятый/старый файл: OSError здесь, а не тихий «успех»
    _write(html, str(path), landscape)
    if not path.exists() or path.stat().st_size == 0:
        raise OSError(f"файл не записан: {path}")


def print_html(html: str, parent, landscape: bool = False) -> None:
    """Диалог печати и печать HTML на выбранный принтер."""
    printer = _printer(landscape)
    if QPrintDialog(printer, parent).exec() != QPrintDialog.Accepted:
        return
    doc = text_document(html)
    doc.print_(printer)
