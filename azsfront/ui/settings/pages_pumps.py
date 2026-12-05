"""Страница «ТРК» окна «Параметры системы»: ТРК, их пистолеты и резервуар каждого пистолета."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QLabel, QTableWidgetItem

from ...stationcfg import pde_addr, remap_codes, valid_side
from .common import Page, bold_font, grey_label
from .pages_fuel import _buttons, _int, _table, _TablePage


def _item(text: str = "", editable: bool = False, check: bool | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
    if editable:
        flags |= Qt.ItemIsEditable
    if check is not None:
        flags |= Qt.ItemIsUserCheckable
        item.setCheckState(Qt.Checked if check else Qt.Unchecked)
    item.setFlags(flags)
    return item


class PumpsPage(_TablePage):
    PUMP_COLUMNS = ["№ ТРК", "Пистолетов", "Линия связи (только просмотр)", "Постоплата"]
    P_NO, P_COUNT, P_LINE, P_POSTPAY = range(4)
    NOZZLE_COLUMNS = ["№ пист.", "Резервуар", "Марка", "Цена, ₽", "Запрет"]
    N_NO, N_TANK, N_FUEL, N_PRICE, N_FORBIDDEN = range(5)

    def __init__(self, page_id: str = "pumps", parent=None):
        super().__init__(page_id, "ТРК", parent)
        self._pump: dict | None = None            # выбранная ТРК (сам словарь — переживает смену номера)
        self.pump_table = _table(self.PUMP_COLUMNS)
        self.body.addWidget(self.pump_table, 1)
        self.add_pump_button, self.delete_pump_button, row = _buttons(self)
        self.add_pump_button.setText("Добавить ТРК")
        self.delete_pump_button.setText("Удалить ТРК")
        row.addStretch(1)
        self.body.addLayout(row)

        self.nozzle_title = QLabel()
        self.nozzle_title.setStyleSheet("padding-top: 6px;")
        self.nozzle_title.setFont(bold_font())
        self.body.addWidget(self.nozzle_title)
        self.nozzle_table = _table(self.NOZZLE_COLUMNS)
        self.body.addWidget(self.nozzle_table, 1)
        self.add_nozzle_button, self.delete_nozzle_button, row = _buttons(self)
        self.add_nozzle_button.setText("Добавить пистолет")
        self.delete_nozzle_button.setText("Удалить пистолет")
        row.addStretch(1)
        self.body.addLayout(row)
        self.body.addWidget(grey_label("Марка и цена только для просмотра — меняются в «Топливо» и «Резервуары». "
                                       "Линия связи назначается в «Устройствах»."))
        self.fields.update({"number": self.pump_table, "tank": self.nozzle_table})

        self.pump_table.itemChanged.connect(self._pump_item_changed)
        self.pump_table.itemSelectionChanged.connect(self._pump_selected)
        self.nozzle_table.itemChanged.connect(self._nozzle_item_changed)
        self.add_pump_button.clicked.connect(self._add_pump)
        self.delete_pump_button.clicked.connect(self._delete_pump)
        self.add_nozzle_button.clicked.connect(self._add_nozzle)
        self.delete_nozzle_button.clicked.connect(self._delete_nozzle)

    # --- данные ---------------------------------------------------------------------------------
    def load(self, cfg: dict) -> None:
        self.cfg = cfg
        self._quiet(self._fill)

    def _pumps(self) -> list[dict]:
        return self.cfg.setdefault("pumps", [])

    def _lines(self) -> list[dict]:
        return self.cfg.get("lines") or []

    def _line_entry(self, pump_no) -> tuple[dict | None, dict | None]:
        for line in self._lines():
            for lp in line.get("pumps") or []:
                if lp.get("pump") == pump_no:
                    return line, lp
        return None, None

    def current_pump(self) -> dict | None:
        return self._pump if self._pump in self._pumps() else None

    def tree_children(self) -> list[tuple[str, str]]:
        return [(f"pump:{p.get('number')}", f"ТРК {p.get('number')}") for p in self._pumps()]

    def select_child(self, child_id: str) -> None:
        if child_id.startswith("pump:"):
            self.select(_int(child_id[5:]))

    def select(self, pump: int | None) -> None:
        for r, p in enumerate(self._pumps()):
            if p.get("number") == pump:
                self.pump_table.selectRow(r)
                return

    # --- заполнение -----------------------------------------------------------------------------
    def _fill(self) -> None:
        pumps = self._pumps()
        if self._pump not in pumps:
            self._pump = pumps[0] if pumps else None
        self.pump_table.setRowCount(0)
        for r, p in enumerate(pumps):
            self.pump_table.insertRow(r)
            line, _lp = self._line_entry(p.get("number"))
            self.pump_table.setItem(r, self.P_NO, _item(str(p.get("number", "")), editable=True))
            self.pump_table.setItem(r, self.P_COUNT, _item(str(len(p.get("nozzles") or []))))
            self.pump_table.setItem(r, self.P_LINE, _item(line.get("name", "") if line else "—"))
            self.pump_table.setItem(r, self.P_POSTPAY, _item(check=bool(p.get("postpay"))))
        if self._pump is not None:
            self.pump_table.selectRow(pumps.index(self._pump))
        self._fill_nozzles()

    def _fill_nozzles(self) -> None:
        table = self.nozzle_table
        keep = table.currentRow()
        table.setRowCount(0)
        p = self.current_pump()
        self.nozzle_title.setText(f"Пистолеты ТРК {p.get('number')}" if p else "Пистолеты")
        for r, n in enumerate((p.get("nozzles") or []) if p else []):
            table.insertRow(r)
            table.setItem(r, self.N_NO, _item(str(n.get("number", "")), editable=True))
            box = QComboBox()
            for t in self.cfg.get("tanks") or []:
                box.addItem(f"{t.get('number')} — {t.get('fuel', '')}", t.get("number"))
            if box.findData(n.get("tank")) < 0:
                box.insertItem(0, "" if n.get("tank") is None else str(n["tank"]), n.get("tank"))
            box.setCurrentIndex(max(box.findData(n.get("tank")), 0))
            box.currentIndexChanged.connect(lambda _i, b=box, k=r: self._tank_changed(k, b))
            table.setCellWidget(r, self.N_TANK, box)
            fuel_name, price = self._fuel_and_price(n.get("tank"))
            table.setItem(r, self.N_FUEL, _item(fuel_name))
            table.setItem(r, self.N_PRICE, _item(price))
            table.setItem(r, self.N_FORBIDDEN, _item(check=bool(n.get("forbidden"))))
        if 0 <= keep < table.rowCount():
            table.selectRow(keep)

    def _fuel_and_price(self, tank_no) -> tuple[str, str]:
        tank = next((t for t in self.cfg.get("tanks") or [] if t.get("number") == tank_no), None)
        if tank is None:
            return "", ""
        fuel = next((f for f in self.cfg.get("fuels") or [] if f.get("name") == tank.get("fuel")), None)
        return str(tank.get("fuel", "")), str(fuel.get("price", "")) if fuel else ""

    def _pump_selected(self) -> None:
        if self._loading:
            return
        r = self.pump_table.currentRow()
        pumps = self._pumps()
        if 0 <= r < len(pumps) and pumps[r] is not self._pump:
            self._pump = pumps[r]
            self._quiet(self._fill_nozzles)

    def _refill(self) -> None:
        """После правки структуры: перерисовать обе таблицы и сообщить окну."""
        self._quiet(self._fill)
        self.clear_error()
        self.changed.emit()

    # --- правки ТРК -----------------------------------------------------------------------------
    def _pump_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        r, col = item.row(), item.column()
        pumps = self._pumps()
        pump = pumps[r]
        if col == self.P_NO:
            value = _int(item.text())
            problem = None
            if value is None or value <= 0:
                problem = "№ ТРК — целое число больше нуля"
            elif any(p is not pump and p.get("number") == value for p in pumps):
                problem = f"ТРК № {value} уже есть"
            if problem:
                self._revert(item, str(pump.get("number", "")), problem, "number")
                return
            old = pump.get("number")
            pump["number"] = value
            for line in self._lines():                          # линии следуют за номером ТРК
                for lp in line.get("pumps") or []:
                    if lp.get("pump") == old:
                        lp["pump"] = value
            self._quiet(lambda: item.setText(str(value)))
            self._quiet(self._fill_nozzles)
        elif col == self.P_POSTPAY:
            pump["postpay"] = item.checkState() == Qt.Checked
        else:
            return
        self._edited()

    def _add_pump(self) -> None:
        pumps = self._pumps()
        no = max((int(p.get("number") or 0) for p in pumps), default=0) + 1
        pumps.append({"number": no, "postpay": False, "nozzles": [{"number": 1, "tank": None, "forbidden": False}]})
        self._pump = pumps[-1]
        self._refill()

    def _delete_pump(self) -> None:
        r = self.pump_table.currentRow()
        pumps = self._pumps()
        if not 0 <= r < len(pumps):
            return
        no = pumps[r].get("number")
        if not self.ask_delete(f"ТРК {no}"):
            return
        del pumps[r]
        for line in self._lines():
            line["pumps"] = [lp for lp in line.get("pumps") or [] if lp.get("pump") != no]
        self._pump = None
        self._refill()

    # --- правки пистолетов ----------------------------------------------------------------------
    def _tank_changed(self, row: int, box: QComboBox) -> None:
        if self._loading:
            return
        p = self.current_pump()
        if p is None:
            return
        p["nozzles"][row]["tank"] = box.currentData()
        fuel_name, price = self._fuel_and_price(box.currentData())

        def show() -> None:
            self.nozzle_table.item(row, self.N_FUEL).setText(fuel_name)
            self.nozzle_table.item(row, self.N_PRICE).setText(price)
        self._quiet(show)
        self._edited()

    def _nozzle_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        p = self.current_pump()
        if p is None:
            return
        nozzle = p["nozzles"][item.row()]
        if item.column() == self.N_NO:
            value = _int(item.text())
            problem = None
            if value is None or value <= 0:
                problem = "№ пистолета — целое число больше нуля"
            elif any(n is not nozzle and n.get("number") == value for n in p["nozzles"]):
                problem = f"Пистолет № {value} у ТРК {p.get('number')} уже есть"
            if problem:
                self._revert(item, str(nozzle.get("number", "")), problem, "number")
                return
            line, lp = self._line_entry(p.get("number"))
            if line is not None and line.get("protocol") == "pde" and valid_side(lp.get("side")):
                remap_codes(line, {pde_addr(lp["side"], nozzle.get("number") or 0): pde_addr(lp["side"], value)})
            addresses = lp.get("addresses") if lp else None
            if addresses is not None and str(nozzle.get("number")) in addresses:
                addresses[str(value)] = addresses.pop(str(nozzle.get("number")))
            nozzle["number"] = value
            self._quiet(lambda: item.setText(str(value)))
        elif item.column() == self.N_FORBIDDEN:
            nozzle["forbidden"] = item.checkState() == Qt.Checked
        else:
            return
        self._edited()

    def _add_nozzle(self) -> None:
        p = self.current_pump()
        if p is None:
            return
        nozzles = p.setdefault("nozzles", [])
        no = max((int(n.get("number") or 0) for n in nozzles), default=0) + 1
        nozzles.append({"number": no, "tank": None, "forbidden": False})
        line, lp = self._line_entry(p.get("number"))
        if lp is not None and line.get("protocol") != "pde":     # PDE: адрес один на ТРК, рукав = номер пистолета
            used = {a for x in line.get("pumps") or [] for a in (x.get("addresses") or {}).values()}
            addr = 1
            while addr in used:
                addr += 1
            lp.setdefault("addresses", {})[str(no)] = addr
        self._refill()
        self.nozzle_table.selectRow(len(nozzles) - 1)

    def _delete_nozzle(self) -> None:
        p = self.current_pump()
        r = self.nozzle_table.currentRow()
        if p is None or not 0 <= r < len(p.get("nozzles") or []):
            return
        no = p["nozzles"][r].get("number")
        del p["nozzles"][r]
        _line, lp = self._line_entry(p.get("number"))
        if lp is not None:
            (lp.get("addresses") or {}).pop(str(no), None)
        self._refill()


def create_pages() -> list[Page]:
    return [PumpsPage()]
