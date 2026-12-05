"""Предпросмотр отчёта листами A4 — ровно как напечатается: тот же PDF, что пишет `pdf_out.save_pdf`
(`pdf_out.pdf_bytes`, в памяти), показан просмотрщиком PDF. Белые листы на сером фоне при любой теме окна;
масштаб: по ширине, целиком, −, +."""

from __future__ import annotations

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ..reports import pdf_out

ZOOM_STEP = 1.25


class PagePreview(QWidget):
    def __init__(self):
        super().__init__()
        self._html = ""
        self._data = QByteArray()                   # байты PDF и буфер живут, пока документ показан
        self._buf: QBuffer | None = None
        self.doc = QPdfDocument(self)
        self.sheet = QPdfView()
        self.sheet.setDocument(self.doc)
        self.sheet.setPageMode(QPdfView.PageMode.MultiPage)
        self.sheet.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.btn_width, self.btn_whole = QPushButton("По ширине"), QPushButton("Целиком")
        self.btn_minus, self.btn_plus = QPushButton("−"), QPushButton("+")
        bar = QHBoxLayout()
        for b in (self.btn_width, self.btn_whole, self.btn_minus, self.btn_plus):
            bar.addWidget(b)
        bar.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.sheet, 1)
        self.btn_width.clicked.connect(lambda: self.sheet.setZoomMode(QPdfView.ZoomMode.FitToWidth))
        self.btn_whole.clicked.connect(lambda: self.sheet.setZoomMode(QPdfView.ZoomMode.FitInView))
        self.btn_minus.clicked.connect(lambda: self._zoom(1 / ZOOM_STEP))
        self.btn_plus.clicked.connect(lambda: self._zoom(ZOOM_STEP))

    def _zoom(self, k: float) -> None:
        f = self.sheet.zoomFactor()
        self.sheet.setZoomMode(QPdfView.ZoomMode.Custom)
        self.sheet.setZoomFactor(f * k)

    def set_html(self, html: str, landscape: bool = False) -> None:
        """Показать HTML листами A4 (книжный / альбомный — как при печати и в PDF)."""
        self._html = html
        self.doc.close()
        if self._buf is not None:
            self._buf.close()
            self._buf = None
        if not html:
            return
        self._data = QByteArray(pdf_out.pdf_bytes(html, landscape))
        self._buf = QBuffer(self._data, self)
        self._buf.open(QIODevice.ReadOnly)
        self.doc.load(self._buf)

    def clear(self) -> None:
        self.set_html("")

    def html(self) -> str:
        return self._html

    def toPlainText(self) -> str:  # noqa: N802 — как у QTextBrowser, на месте которого стоит
        return pdf_out.text_document(self._html).toPlainText() if self._html else ""

    def page_count(self) -> int:
        return self.doc.pageCount()

    def is_landscape(self) -> bool:
        size = self.doc.pagePointSize(0) if self.doc.pageCount() else None
        return bool(size and size.width() > size.height())
