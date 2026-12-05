"""Страницы второго окна: блокнот оператора, акт технологического отпуска, справка."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (QDateTimeEdit, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QTextBrowser, QVBoxLayout, QWidget)

from ..reports import pdf_out
from ..reports.doc import Doc, is_wide
from ..reports.html_out import to_html
from ..reports.tech_act import default_period, tech_act, tech_act_doc
from ..reports.xlsx_out import save_xlsx

HELP_TEXT = ("0..9, стрелки, Home, End — выбор поста\n"
             "Enter — заказ: сначала основание (↑ ↓, 1–9, Enter), потом ввод\n"
             "F2 и «/» — рубли / литры\n"
             "Пробел — Пуск (разрешить отпуск)\n"
             "F9 — Стоп/Старт поста\n"
             "«Отменить заказ» — снять заказ с поста (идёт налив — с остановом); налитое — в журнал\n"
             "Ctrl+F9 — блокировать все (Стоп все)\n"
             "F11 — до полного бака\n"
             "Esc — закрыть окно\n"
             "F12 — недоступна оператору")


class BloknotPage(QWidget):
    def __init__(self, path: str, report=None, saved=None):
        super().__init__()
        self.path = Path(path)
        self.report = report or (lambda msg: None)  # куда сообщить об ошибке файла
        self.saved = saved or (lambda: None)        # запись удалась (снять прежнее красное сообщение)
        self.read_failed = False
        self.edit = QPlainTextEdit()
        try:
            self.edit.setPlainText(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass                                    # файла ещё нет — чистый блокнот
        except (OSError, ValueError) as e:          # нечитаемый или не UTF-8 файл: его не трогаем
            self.read_failed = True
            self.edit.setReadOnly(True)
            self.edit.setPlaceholderText("Файл блокнота не прочитан — он не изменяется")
            self.report(f"Не удалось прочитать блокнот: {e}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.edit)

    def on_close(self) -> None:
        if self.read_failed:                        # иначе пустой текст затёр бы непрочитанный файл
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(self.edit.toPlainText(), encoding="utf-8")
        except (OSError, ValueError) as e:
            self.report(f"Не удалось сохранить блокнот: {e}")
            return
        self.saved()


class HelpPage(QLabel):
    def __init__(self):
        super().__init__(HELP_TEXT)
        self.setWordWrap(True)


class ActPage(QWidget):
    def __init__(self, journal, basis_name: str, station_name: str, pdf_dir: str, now: datetime | None = None,
                 shift_period: tuple[datetime, datetime] | None = None):
        super().__init__()
        self.journal, self.basis_name, self.station_name = journal, basis_name, station_name
        self.pdf_dir = Path(pdf_dir)
        start, end = shift_period or default_period(now or datetime.now())
        self.start = QDateTimeEdit(QDateTime(start))
        self.end = QDateTimeEdit(QDateTime(end))
        for e in (self.start, self.end):
            e.setDisplayFormat("dd.MM.yyyy HH:mm")
            e.setCalendarPopup(True)
        self.technician = QLineEdit()
        self.organization = QLineEdit()
        self.preview = QTextBrowser()
        self.btn_print = QPushButton("Печать")
        self.btn_pdf = QPushButton("PDF")
        self.btn_excel = QPushButton("Excel")
        self.info = QLabel()
        form = QFormLayout()
        form.addRow("с", self.start)
        form.addRow("по", self.end)
        form.addRow("Представитель", self.technician)
        form.addRow("Организация", self.organization)
        buttons = QHBoxLayout()
        buttons.addWidget(self.btn_print)
        buttons.addWidget(self.btn_pdf)
        buttons.addWidget(self.btn_excel)
        buttons.addWidget(self.info, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(form)
        lay.addWidget(self.preview, 1)
        lay.addLayout(buttons)
        for e in (self.start, self.end):
            e.dateTimeChanged.connect(self.rebuild)
        for e in (self.technician, self.organization):
            e.textChanged.connect(self.rebuild)
        self.btn_print.clicked.connect(self.print_act)
        self.btn_pdf.clicked.connect(self.save_pdf)
        self.btn_excel.clicked.connect(self.save_excel)
        self.rebuild()

    def doc(self) -> Doc:
        act = tech_act(self.journal, self.basis_name,
                       self.start.dateTime().toPython(), self.end.dateTime().toPython())
        return tech_act_doc(act, self.station_name, technician=self.technician.text().strip(),
                            organization=self.organization.text().strip())

    def html(self) -> str:
        return to_html(self.doc())

    def rebuild(self) -> None:
        self.preview.setHtml(self.html())

    def print_act(self) -> None:
        pdf_out.print_html(self.html(), self, is_wide(self.doc()))

    def _save(self, ext: str, write) -> Path | None:
        """Записать акт в папку PDF рабочего места; ошибка записи — текст в строке состояния."""
        doc = self.doc()
        path = self.pdf_dir / f"{doc.file_stem}.{ext}"
        try:
            write(doc, path)
        except OSError as e:
            self.info.setText(f"Не сохранено: {e}")
            return None
        self.info.setText(f"Сохранено: {path}")
        return path

    def save_pdf(self) -> Path | None:
        return self._save("pdf", lambda doc, path: pdf_out.save_pdf(to_html(doc), path, is_wide(doc)))

    def save_excel(self) -> Path | None:
        return self._save("xlsx", save_xlsx)
