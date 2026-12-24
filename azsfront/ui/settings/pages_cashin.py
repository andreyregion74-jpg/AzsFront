"""Страница «Устройства → Купюроприёмник» окна «Параметры системы»: порт, номиналы, предел суммы, кассета."""

from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QSpinBox)

from ...cashin.base import DEFAULTS, DRIVER_NAMES
from ...stationcfg import CASHIN_PAGE
from .common import com_ports, grey_label, make_combo, set_combo
from .pages_general import _Guarded

NOMINALS = [10, 50, 100, 200, 500, 1000, 2000, 5000]


def apply_cashin(cfg: dict, driver: str) -> dict:
    """Раздел `cash_acceptor` под выбранный драйвер; уже заданные значения остаются."""
    c = cfg.setdefault("cash_acceptor", {})
    c["driver"] = driver
    for key, value in DEFAULTS.items():
        c.setdefault(key, list(value) if isinstance(value, list) else value)
    return c


class CashinPage(_Guarded):
    check_window = None         # () -> None: окно проверки; назначает главное меню

    def __init__(self, page_id: str = CASHIN_PAGE, parent=None):
        super().__init__(page_id, "Купюроприёмник", parent)
        form = QFormLayout()
        self.driver = make_combo(list(DRIVER_NAMES.items()))
        form.addRow("Драйвер", self.driver)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.addItems([*com_ports(), "emulator"])
        self.port.setToolTip("COM-порт, tcp://адрес:порт или emulator — встроенный эмулятор для проверки")
        form.addRow("Порт", self.port)
        self.baudrate = make_combo([(b, str(b)) for b in (9600, 19200)])
        form.addRow("Скорость", self.baudrate)
        self.max_amount = QSpinBox()
        self.max_amount.setRange(10, 1_000_000)
        self.max_amount.setSingleStep(500)
        self.max_amount.setSuffix(" ₽")
        form.addRow("Наличных за один раз, не больше", self.max_amount)
        self.capacity = QSpinBox()
        self.capacity.setRange(1, 10_000)
        form.addRow("Ёмкость кассеты, купюр", self.capacity)
        self.warn = QSpinBox()
        self.warn.setRange(1, 10_000)
        form.addRow("Предупреждать, когда в кассете", self.warn)
        self.body.addLayout(form)
        self.nominals = QGroupBox("Принимать купюры")
        grid = QGridLayout(self.nominals)
        self.boxes = {}
        for i, n in enumerate(NOMINALS):
            box = QCheckBox(f"{n} ₽")
            box.toggled.connect(self._write)
            self.boxes[n] = box
            grid.addWidget(box, i // 4, i % 4)
        self.body.addWidget(self.nominals)
        note = grey_label("Приём новых купюр зависит от прошивки приёмника — проверьте настоящими купюрами каждого "
                          "номинала и выпуска.")
        note.setWordWrap(True)
        self.body.addWidget(note)
        row = QHBoxLayout()
        self.check_button = QPushButton("Проверка купюроприёмника…")
        self.check_button.clicked.connect(self._check)
        row.addWidget(self.check_button)
        row.addStretch(1)
        self.body.addLayout(row)
        self.check_note = QLabel("")
        self.check_note.setWordWrap(True)
        self.body.addWidget(self.check_note)
        self.body.addStretch(1)
        self.fields.update({"driver": self.driver, "port": self.port, "baudrate": self.baudrate,
                            "max_amount": self.max_amount, "cassette_capacity": self.capacity,
                            "cassette_warn": self.warn, "denominations": self.nominals})
        for box in (self.driver, self.baudrate):
            box.currentIndexChanged.connect(self._write)
        self.port.editTextChanged.connect(self._write)
        for spin in (self.max_amount, self.capacity, self.warn):
            spin.valueChanged.connect(self._write)

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        c = {**DEFAULTS, **(cfg.get("cash_acceptor") or {})}
        self._loading = True
        try:
            set_combo(self.driver, c.get("driver") or "")
            if self.port.currentText() != str(c["port"]):
                self.port.setEditText(str(c["port"]))
            set_combo(self.baudrate, c["baudrate"])
            for spin, key in ((self.max_amount, "max_amount"), (self.capacity, "cassette_capacity"),
                              (self.warn, "cassette_warn")):
                spin.setValue(int(c[key]))
            for n, box in self.boxes.items():
                box.setChecked(n in c["denominations"])
        finally:
            self._loading = False

    def _write(self, *_a) -> None:
        if self._loading:
            return
        c = apply_cashin(self.cfg, self.driver.currentData())
        c.update(port=self.port.currentText().strip(), baudrate=self.baudrate.currentData(),
                 max_amount=self.max_amount.value(), cassette_capacity=self.capacity.value(),
                 cassette_warn=self.warn.value(), denominations=[n for n, b in self.boxes.items() if b.isChecked()])
        self._edited()

    def _check(self) -> None:
        problem = self.check_window() if self.check_window else "Проверка доступна из главного меню программы."
        self.check_note.setText(problem or "")


def create_pages() -> list:
    return [CashinPage()]
