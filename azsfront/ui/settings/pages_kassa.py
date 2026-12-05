"""Страница «Устройства → Касса» окна «Параметры системы»: драйвер, юрлицо кассы, файлы эмулятора."""

from __future__ import annotations

import copy
import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QCheckBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox

from ...kassa import probe
from ...kassa.atol import DEFAULTS as ATOL_DEFAULTS
from ...kassa.base import DRIVER_NAMES
from ...kassa.poscenter import BAUD_CODES, DEFAULTS as POSCENTER_DEFAULTS, TIME_ZONES
from ...stationcfg import CASHBOX_PAGE, TAX_SYSTEMS
from .common import ComPortBox, com_numbers, error_red, grey_text, make_combo, set_combo
from .pages_general import _Guarded

EMUL_DEFAULTS = {"receipts_file": "data/kassa_emul.txt", "state_file": "data/kassa_emul.json",
                 "commands_file": "data/kassa_emul_cmd.txt"}


def apply_driver(k: dict, driver: str, entities: list[dict] | None = None) -> dict:
    """Раздел `kassa` конфига под выбранный драйвер: параметры драйвера по умолчанию, юрлицо — единственное, если оно одно."""
    k["driver"] = driver
    if k.get("legal_entity") is None and entities and len(entities) == 1:
        k["legal_entity"] = entities[0].get("code")
    if driver == "emul":
        emul = k.setdefault("emul", {})
        for key, value in EMUL_DEFAULTS.items():
            emul.setdefault(key, value)
    elif driver == "atol":
        k.setdefault("atol", dict(ATOL_DEFAULTS))
    elif driver == "poscenter":
        k.setdefault("poscenter", dict(POSCENTER_DEFAULTS))
    return k


class KassaPage(_Guarded):
    def __init__(self, page_id: str = CASHBOX_PAGE, parent=None):
        super().__init__(page_id, "Касса", parent)
        form = QFormLayout()
        self.driver = make_combo(list(DRIVER_NAMES.items()))
        form.addRow("Касса", self.driver)
        self.entity = make_combo([])
        form.addRow("Юрлицо кассы", self.entity)
        self.sno = make_combo([(t, t) for t in TAX_SYSTEMS])
        self.sno.setToolTip("Система налогообложения юрлица (то же поле, что в «Реквизитах»); уходит в каждый чек")
        form.addRow("Система налогообложения", self.sno)
        self.receipts_file = QLineEdit()
        self.receipts_label = "Файл чеков эмулятора"
        form.addRow(self.receipts_label, self.receipts_file)
        self.form = form
        self.body.addLayout(form)

        # драйвер Посцентр (COM Addin.DrvFR через 32-битный PowerShell)
        self.poscenter_box = QGroupBox("Посцентр")
        pf = QFormLayout(self.poscenter_box)
        self.connection = make_combo([("com", "COM-порт"), ("tcp", "TCP (Ethernet)")])
        pf.addRow("Подключение", self.connection)
        self.com_port = ComPortBox()
        pf.addRow("COM-порт", self.com_port)
        self.baudrate = make_combo([(b, str(b)) for b in BAUD_CODES])
        pf.addRow("Скорость", self.baudrate)
        self.ip = QLineEdit()
        pf.addRow("IP-адрес", self.ip)
        self.tcp_port = QSpinBox()
        self.tcp_port.setRange(1, 65535)
        pf.addRow("TCP-порт", self.tcp_port)
        self.password = QLineEdit()
        self.password.setMaxLength(8)
        pf.addRow("Пароль кассы", self.password)
        self.byte_timeout = QSpinBox()
        self.byte_timeout.setRange(0, 255)
        pf.addRow("Таймаут приёма байта", self.byte_timeout)
        self.cashless_summ = QSpinBox()
        self.cashless_summ.setRange(2, 13)
        pf.addRow("Тип оплаты для безнала (Summ)", self.cashless_summ)
        self.powershell = QLineEdit()
        self.powershell.setPlaceholderText("по умолчанию — 32-битный PowerShell Windows")
        pf.addRow("PowerShell", self.powershell)
        self.tz_auto = QCheckBox("Устанавливать часовую зону перед открытием смены")
        pf.addRow(self.tz_auto)
        self.timezone = make_combo([(k, f"{k} — {v}") for k, v in TIME_ZONES.items()])
        pf.addRow("Часовая зона", self.timezone)
        self.position = QLineEdit()
        self.position.setPlaceholderText("напр. оператор — в чеке «оператор Иванов И. И.»")
        pf.addRow("Должность кассира", self.position)
        self.dep_report = QCheckBox("Печатать отчёт по секциям перед Z-отчётом")
        pf.addRow(self.dep_report)
        self.body.addWidget(self.poscenter_box)

        # драйвер АТОЛ 10 (fptr10.dll, ставится отдельно — «Драйвер ККТ 10»)
        self.atol_box = QGroupBox("АТОЛ 10")
        af = QFormLayout(self.atol_box)
        self.a_connection = make_combo([("com", "COM-порт"), ("tcp", "TCP (Ethernet)"), ("usb", "USB")])
        af.addRow("Подключение", self.a_connection)
        self.a_com_port = ComPortBox()
        af.addRow("COM-порт", self.a_com_port)
        self.a_baudrate = make_combo([(b, str(b)) for b in (9600, 19200, 38400, 57600, 115200)])
        af.addRow("Скорость", self.a_baudrate)
        self.a_ip = QLineEdit()
        af.addRow("IP-адрес", self.a_ip)
        self.a_tcp_port = QSpinBox()
        self.a_tcp_port.setRange(1, 65535)
        af.addRow("TCP-порт", self.a_tcp_port)
        self.a_model = QSpinBox()
        self.a_model.setRange(0, 999)
        self.a_model.setToolTip("500 — определить модель автоматически")
        af.addRow("Модель (500 — авто)", self.a_model)
        self.a_library = QLineEdit()
        self.a_library.setPlaceholderText("по умолчанию — из реестра, куда ставит драйвер")
        af.addRow("Папка драйвера (fptr10.dll)", self.a_library)
        self.body.addWidget(self.atol_box)

        # проверка связи и поиск — по настройкам со страницы (ещё не сохранённым)
        self.check_button = QPushButton("Проверка связи")
        self.search_button = QPushButton("Поиск оборудования")
        self.search_button.setToolTip("Перебрать свободные COM-порты и скорости (драйвер Посцентр)")
        self.probe_label = QLabel("")
        self.probe_label.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(self.check_button)
        row.addWidget(self.search_button)
        row.addStretch(1)
        self.body.addLayout(row)
        self.body.addWidget(self.probe_label)
        self.body.addStretch(1)
        self.check_button.clicked.connect(self.check_link)
        self.search_button.clicked.connect(self.search_device)
        self._job: threading.Thread | None = None
        self._job_box: dict = {}
        self._job_timer = QTimer(self)
        self._job_timer.setInterval(100)
        self._job_timer.timeout.connect(self._job_poll)
        self.fields.update({"driver": self.driver, "legal_entity": self.entity, "receipts_file": self.receipts_file,
                            "connection": self.connection, "com_port": self.com_port, "baudrate": self.baudrate,
                            "ip": self.ip, "tcp_port": self.tcp_port, "password": self.password,
                            "byte_timeout": self.byte_timeout, "cashless_summ": self.cashless_summ,
                            "powershell": self.powershell})
        self._atol_widgets = (self.a_connection, self.a_com_port, self.a_baudrate, self.a_ip, self.a_tcp_port,
                              self.a_model, self.a_library)
        for box in (self.a_connection, self.a_baudrate):
            box.currentIndexChanged.connect(self._write_atol)
        for spin in (self.a_com_port, self.a_tcp_port, self.a_model):
            spin.valueChanged.connect(self._write_atol)
        for edit in (self.a_ip, self.a_library):
            edit.editingFinished.connect(self._write_atol)
        self.driver.currentIndexChanged.connect(self._write)
        self.entity.currentIndexChanged.connect(self._write)
        self.receipts_file.editingFinished.connect(self._write)
        for box in (self.connection, self.baudrate):
            box.currentIndexChanged.connect(self._write_poscenter)
        for spin in (self.com_port, self.tcp_port, self.byte_timeout, self.cashless_summ):
            spin.valueChanged.connect(self._write_poscenter)
        for edit in (self.ip, self.password, self.powershell, self.position):
            edit.editingFinished.connect(self._write_poscenter)
        for box in (self.tz_auto, self.dep_report):
            box.toggled.connect(self._write_poscenter)
        self.timezone.currentIndexChanged.connect(self._write_poscenter)
        self.sno.currentIndexChanged.connect(self._write_sno)

    probe_check = None      # (раздел kassa) -> (связь есть, текст); назначает окно от главного меню (работающая касса)
    probe_search = None     # (раздел kassa, progress) -> (параметры | None, текст)

    def _kassa(self) -> dict:
        return self.cfg.setdefault("kassa", {})

    def _entity(self) -> dict | None:
        code = self.entity.currentData()
        return next((e for e in self.cfg.get("legal_entities") or [] if e.get("code") == code), None)

    def _show_sno(self) -> None:
        e = self._entity()
        self.sno.setEnabled(e is not None)
        set_combo(self.sno, (e or {}).get("tax_system") or TAX_SYSTEMS[0])

    def _write_sno(self, *_args) -> None:
        e = self._entity()
        if self._loading or e is None:
            return
        e["tax_system"] = self.sno.currentData()
        self._edited()

    # --- проверка связи и поиск ---------------------------------------------------------------
    def _start_job(self, title: str, work) -> None:
        if self._job is not None:
            return
        self._job_box = {"progress": title}
        self.probe_label.setStyleSheet(f"color: {grey_text()};")
        self.probe_label.setText(title)
        for b in (self.check_button, self.search_button):
            b.setEnabled(False)

        def run():
            try:
                self._job_box["result"] = work()
            except Exception as e:  # noqa: BLE001
                self._job_box["result"] = (False, f"{type(e).__name__}: {e}")

        self._job = threading.Thread(target=run, name="kassa-probe", daemon=True)
        self._job.start()
        self._job_timer.start()

    def _job_poll(self) -> None:
        box = self._job_box
        if "result" not in box:
            self.probe_label.setText(box.get("progress", ""))
            return
        self._job_timer.stop()
        self._job = None
        for b in (self.check_button, self.search_button):
            b.setEnabled(True)
        self._show_fields()
        box.get("done", lambda r: None)(box["result"])

    def wait_job(self, timeout: float = 30.0) -> None:
        """Дождаться проверки (для тестов): поток и разбор результата."""
        if self._job is not None:
            self._job.join(timeout)
            self._job_poll()

    def check_link(self) -> None:
        kcfg = copy.deepcopy(self._kassa())
        fn = self.probe_check or (lambda k: probe.check(k))

        def done(result):
            ok, text = result
            self.probe_label.setStyleSheet(f"color: {theme_ok() if ok else error_red()};")
            self.probe_label.setText(text)

        self._start_job("Проверка связи…", lambda: fn(kcfg))
        self._job_box["done"] = done

    def search_device(self) -> None:
        kcfg = copy.deepcopy(self._kassa())
        box_ref = {}

        def progress(text: str) -> None:
            box_ref["box"]["progress"] = f"Поиск: {text}…"

        fn = self.probe_search or (lambda k, pr: probe.search(k, com_numbers(), progress=pr))

        def done(result):
            params, text = result
            self.probe_label.setStyleSheet(f"color: {theme_ok() if params else error_red()};")
            self.probe_label.setText(text + (" Параметры подставлены — сохраните настройки." if params else ""))
            if params:
                self._kassa()["poscenter"] = {**(self._kassa().get("poscenter") or {}), **params}
                self._loading = True
                try:
                    self._load_poscenter(self._kassa()["poscenter"])
                finally:
                    self._loading = False
                self._edited()

        self._start_job("Поиск оборудования…", lambda: fn(kcfg, progress))
        box_ref["box"] = self._job_box
        self._job_box["done"] = done

    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        k = cfg.get("kassa") or {}
        self._loading = True
        try:
            set_combo(self.driver, k.get("driver") or "")
            self.entity.clear()
            self.entity.addItem("—", None)
            for e in cfg.get("legal_entities") or []:
                self.entity.addItem(f"{e.get('code')} — {e.get('name', '')}", e.get("code"))
            if k.get("legal_entity") is not None and self.entity.findData(k["legal_entity"]) < 0:
                self.entity.addItem(str(k["legal_entity"]), k["legal_entity"])      # битая ссылка видна
            set_combo(self.entity, k.get("legal_entity"))
            self._show_sno()
            self.receipts_file.setText(str((k.get("emul") or {}).get("receipts_file", "")))
            self._load_poscenter(k.get("poscenter") or {})
            self._load_atol(k.get("atol") or {})
            self._show_fields()
        finally:
            self._loading = False

    def _load_poscenter(self, pc: dict) -> None:
        pc = {**POSCENTER_DEFAULTS, **pc}
        set_combo(self.connection, pc["connection"])
        self.com_port.setValue(int(pc["com_port"]) if str(pc["com_port"]).isdigit() else 1)
        set_combo(self.baudrate, int(pc["baudrate"]) if str(pc["baudrate"]).isdigit() else 115200)
        self.ip.setText(str(pc["ip"] or ""))
        self.tcp_port.setValue(int(pc["tcp_port"]) if str(pc["tcp_port"]).isdigit() else 7778)
        self.password.setText(str(pc["password"]))
        self.byte_timeout.setValue(int(pc["byte_timeout"]) if str(pc["byte_timeout"]).isdigit() else 100)
        self.cashless_summ.setValue(int(pc["cashless_summ"]) if str(pc["cashless_summ"]).isdigit() else 2)
        self.powershell.setText(str(pc["powershell"] or ""))
        self.tz_auto.setChecked(bool(pc.get("timezone_auto")))
        set_combo(self.timezone, int(pc.get("timezone") or 2) if str(pc.get("timezone") or 2).isdigit() else 2)
        self.position.setText(str(pc.get("cashier_position") or ""))
        self.dep_report.setChecked(bool(pc.get("department_report_before_z")))

    def _load_atol(self, a: dict) -> None:
        a = {**ATOL_DEFAULTS, **a}
        set_combo(self.a_connection, a["connection"])
        self.a_com_port.setValue(int(a["com_port"]) if str(a["com_port"]).isdigit() else 1)
        set_combo(self.a_baudrate, int(a["baudrate"]) if str(a["baudrate"]).isdigit() else 115200)
        self.a_ip.setText(str(a["ip"] or ""))
        self.a_tcp_port.setValue(int(a["tcp_port"]) if str(a["tcp_port"]).isdigit() else 5555)
        self.a_model.setValue(int(a["model"]) if str(a["model"]).isdigit() else 500)
        self.a_library.setText(str(a["library_path"] or ""))

    def _show_fields(self) -> None:
        driver = self.driver.currentData()
        emul = driver == "emul"
        self.receipts_file.setEnabled(emul)
        self.receipts_file.setHidden(not emul)
        label = self.form.labelForField(self.receipts_file)
        if label is not None:
            label.setHidden(not emul)
        self.poscenter_box.setHidden(driver != "poscenter")
        self.atol_box.setHidden(driver != "atol")
        tcp = self.connection.currentData() == "tcp"
        for w in (self.com_port, self.baudrate):
            w.setEnabled(not tcp)
        for w in (self.ip, self.tcp_port):
            w.setEnabled(tcp)
        self.timezone.setEnabled(self.tz_auto.isChecked())
        self.check_button.setEnabled(bool(driver) and self._job is None)
        self.search_button.setEnabled(driver == "poscenter" and self._job is None)
        self.search_button.setHidden(driver != "poscenter")
        a_conn = self.a_connection.currentData()
        for w in (self.a_com_port, self.a_baudrate):
            w.setEnabled(a_conn == "com")
        for w in (self.a_ip, self.a_tcp_port):
            w.setEnabled(a_conn == "tcp")

    def _write_poscenter(self, *_args) -> None:
        if self._loading or self.driver.currentData() != "poscenter":
            return
        pw = self.password.text().strip()
        self._kassa()["poscenter"] = {
            **(self._kassa().get("poscenter") or {}),
            "connection": self.connection.currentData(), "com_port": self.com_port.value(),
            "baudrate": self.baudrate.currentData(), "ip": self.ip.text().strip(), "tcp_port": self.tcp_port.value(),
            "password": int(pw) if pw.isdigit() else pw, "byte_timeout": self.byte_timeout.value(),
            "cashless_summ": self.cashless_summ.value(), "powershell": self.powershell.text().strip(),
            "timezone_auto": self.tz_auto.isChecked(), "timezone": self.timezone.currentData(),
            "cashier_position": self.position.text().strip(),
            "department_report_before_z": self.dep_report.isChecked()}
        self._show_fields()
        self._edited()

    def _write_atol(self, *_args) -> None:
        if self._loading or self.driver.currentData() != "atol":
            return
        old = self._kassa().get("atol") or {}
        self._kassa()["atol"] = {
            **old, "connection": self.a_connection.currentData(), "com_port": self.a_com_port.value(),
            "baudrate": self.a_baudrate.currentData(), "ip": self.a_ip.text().strip(),
            "tcp_port": self.a_tcp_port.value(), "model": self.a_model.value(),
            "library_path": self.a_library.text().strip()}
        self._show_fields()
        self._edited()

    def _write(self, *_args) -> None:
        if self._loading:
            return
        k = self._kassa()
        k["driver"] = self.driver.currentData()
        k["legal_entity"] = self.entity.currentData()
        self._loading = True
        try:
            self._show_sno()
        finally:
            self._loading = False
        if k["driver"] == "emul":
            emul = k.setdefault("emul", {})
            for key, value in EMUL_DEFAULTS.items():
                emul.setdefault(key, value)
            text = self.receipts_file.text().strip()
            if text:
                emul["receipts_file"] = text
            self._loading = True
            self.receipts_file.setText(emul["receipts_file"])
            self._loading = False
        elif k["driver"] == "atol" and "atol" not in k:
            k["atol"] = dict(ATOL_DEFAULTS)
            self._loading = True
            self._load_atol(k["atol"])
            self._loading = False
        elif k["driver"] == "poscenter" and "poscenter" not in k:
            k["poscenter"] = dict(POSCENTER_DEFAULTS)
            self._loading = True
            self._load_poscenter(k["poscenter"])
            self._loading = False
        self._show_fields()
        self._edited()


def theme_ok() -> str:
    from .. import theme
    return theme.tok("ok_green")


def create_pages() -> list:
    return [KassaPage()]
