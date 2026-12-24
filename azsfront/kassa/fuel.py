"""Чек по налитому топливу («по факту»): собрать по строке журнала наливов и настройкам, решить — печатать сразу
или ждать выбора оператора ЧЕК / БЕЗ ЧЕКА, отправить в службу кассы, повторить, закрыть без чека. Без Qt.

События (`on_event`), из потока окна или службы кассы: ("printed", rid), ("failed", (rid, pump, текст)),
("choice", pump) — пост ждёт выбора, ("cleared", rid) — закрыт без чека."""

from __future__ import annotations

from decimal import Decimal
from typing import Callable

from ..controller import AFTER_EMERGENCY_CHECK
from ..protocols.common import money
from .journal import CHOICE, ERROR, NO_RECEIPT, PENDING, PRINTED, ReceiptJournal
from .model import KassaError, Payment, Receipt, ReceiptKind, ReceiptLine, ReceiptResult
from .service import KassaService
from ..shift.journal import ShiftJournal

QTY = Decimal("0.001")
TIMEOUT_TEXT = "Касса не ответила вовремя — проверьте ленту кассы, прежде чем повторять"
AFTER_EMERGENCY_TEXT = "Налив после аварийного сброса — чек мог быть уже напечатан, проверьте ленту кассы"
MISSING_TEXT = "Чек не создан — проверьте налив и напечатайте чек"


def _dec(x) -> Decimal | None:
    return Decimal(str(x)) if x not in (None, "") else None


class FuelReceipts:
    def __init__(self, config: dict, journal: ReceiptJournal, service: KassaService | None,
                 shifts: ShiftJournal | None = None, who: Callable[[], tuple[str, str]] | None = None):
        """`who` — (ФИО, ИНН) вошедшего пользователя: кассир чеков, пока смена не открыта."""
        self.config, self.journal, self.service, self.shifts = config, journal, service, shifts
        self.who = who
        self.on_event: Callable[[str, object], None] = lambda kind, data: None

    @property
    def enabled(self) -> bool:
        return self.service is not None

    # ---------- настройки ----------

    def _payments(self) -> dict:
        return self.config.get("payments") or {}

    def _default_basis(self) -> str:
        pays = self._payments()
        live = [n for n, p in pays.items() if not (p or {}).get("tech")]
        return next((n for n in live if (pays[n] or {}).get("default")), live[0] if live else "")

    def basis_needs_receipt(self, payment: str) -> bool:
        p = self._payments().get(payment) or {}
        return self.enabled and not p.get("tech") and bool(p.get("receipt", True))

    def _entity(self, code) -> dict | None:
        return next((e for e in self.config.get("legal_entities") or [] if e.get("code") == code), None)

    # ---------- чек ----------

    def _cashier(self) -> tuple[str, str]:
        """Кассир чеков: старший открытой смены (даже если его удалили), без смены — вошедший пользователь,
        без пользователей (старый режим) — из настроек рабочего места."""
        shift = self.shifts.current() if self.shifts is not None else None
        if shift is not None:
            return shift.opened_by.strip(), shift.opened_inn
        if self.who is not None:
            name, inn = self.who()
            return name.strip(), inn
        ws = self.config.get("workstation") or {}
        return str(ws.get("cashier") or "").strip(), str(ws.get("cashier_inn") or "")

    def build(self, row: dict, payment: str, cashier: tuple[str, str] | None = None) -> Receipt:
        """`cashier` — (ФИО, ИНН), записанные в чеке прошлой смены; без него — кассир текущей смены/настроек."""
        def bad(text: str):
            raise KassaError("bad_receipt", text)

        cashier, cashier_inn = cashier if cashier is not None else self._cashier()
        if not cashier:
            bad("Не указан кассир: войдите (кнопка «Пароль»)")
        kassa_code = (self.config.get("kassa") or {}).get("legal_entity")
        entity = self._entity(kassa_code)
        if entity is None:
            bad("Не задано юрлицо кассы (Параметры системы → Устройства → Касса)")
        fuel_name = row["fuel"]
        fuel = next((f for f in self.config.get("fuels") or [] if f.get("name") == fuel_name), {})
        code = fuel.get("legal_entity")
        alone = len(self.config.get("legal_entities") or []) == 1
        if code != kassa_code and not (code is None and alone):
            other = self._entity(code)
            bad(f"Нет кассы для юрлица «{other['name'] if other else 'не задано'}» (топливо {fuel_name})")
        if fuel.get("tax_group") in (None, ""):
            bad(f"У топлива {fuel_name} не задана налоговая группа")
        if not fuel.get("subject"):
            bad(f"У топлива {fuel_name} не задан признак предмета расчёта")
        if fuel.get("section") in (None, ""):
            bad(f"У топлива {fuel_name} не задана секция")
        price, qty, amount = _dec(row.get("base_price")) or _dec(row["price"]), _dec(row["volume"]).quantize(QTY), money(_dec(row["amount"]))
        if amount > money(price * qty):
            bad("Сумма налива больше цены × литры — проверьте налив")
        line = ReceiptLine(fuel_name, price, qty, amount, int(fuel["tax_group"]), str(fuel["subject"]),
                           int(fuel["section"]), unit=str(fuel.get("unit") or "л"))
        # чек по факту: оплата = сумма налива, без «принято» и сдачи (возврат за недолив — по журналу)
        kind = (self._payments().get(payment) or {}).get("kind", "cash")
        pays = [Payment("cash" if kind == "cash" else "cashless", amount)]
        return Receipt(ReceiptKind.SELL, str(entity.get("tax_system") or ""), cashier,
                       cashier_inn, [line], pays, fact=True,
                       entity_name=str(entity.get("name") or ""), entity_inn=str(entity.get("inn") or ""))

    def _build(self, row: dict, payment: str, cashier: tuple[str, str] | None = None) -> Receipt:
        """build, но любой сбой (не только KassaError) — ошибка чека, а не потерянная запись."""
        try:
            return self.build(row, payment, cashier)
        except KassaError:
            raise
        except Exception as e:  # noqa: BLE001 — испорченная настройка или строка журнала
            raise KassaError("bad_receipt", f"Чек не собран: {e}") from e

    def on_fill(self, row: dict) -> int | None:
        """Налив записан в журнал: создать запись о чеке (и печатать, если выбор не нужен)."""
        if not self.enabled or row.get("paid") == "0":      # постоплата: чек — после оплаты
            return None
        payment, pump, amount = row.get("payment") or "", row.get("pump"), _dec(row.get("amount")) or Decimal(0)
        if amount == 0 or not _dec(row.get("volume")):  # пустой налив («Отменить заказ», сброс без налива) — без чека
            return None
        if row.get("counter_check") == AFTER_EMERGENCY_CHECK:   # тот же налив мог быть уже закрыт с чеком
            err = KassaError("bad_receipt", AFTER_EMERGENCY_TEXT)
            rid = self.journal.add(row.get("id"), pump, payment or self._default_basis(), amount, ERROR, error=err)
            self.on_event("failed", (rid, pump, err.text))
            return rid
        if not payment:                                 # налив без заказа — решает оператор
            rid = self.journal.add(row.get("id"), pump, self._default_basis(), amount, CHOICE)
            self.on_event("choice", pump)
            return rid
        if not self.basis_needs_receipt(payment):
            return None
        try:
            receipt = self._build(row, payment)
        except KassaError as e:
            rid = self.journal.add(row.get("id"), pump, payment, amount, ERROR, error=e)
            self.on_event("failed", (rid, pump, e.text))
            return rid
        # закрыто программой по сроку — выбирать «Чек» / «Без чека» некому, чек печатается сразу
        if (self._payments().get(payment) or {}).get("allow_no_receipt") and row.get("auto_closed") != "1":
            rid = self.journal.add(row.get("id"), pump, payment, amount, CHOICE, receipt)
            self.on_event("choice", pump)
            return rid
        rid = self.journal.add(row.get("id"), pump, payment, amount, PENDING, receipt)
        self._send(rid, pump, receipt)
        return rid

    def _fill_row(self, fill_id) -> dict | None:
        with self.journal.lock:
            cur = self.journal.db.execute("SELECT * FROM fills WHERE id = ?", (fill_id,))
            cols = [c[0] for c in cur.description]
            r = cur.fetchone()
        return dict(zip(cols, r)) if r else None

    def print_receipt(self, rid: int) -> None:
        """«Чек» (выбор оператора) и «Повторить» (после сбоя): чек заново по строке налива и текущим настройкам."""
        rec = self.journal.get(rid)
        if rec["state"] in (PENDING, PRINTED, NO_RECEIPT) or not self.enabled:
            return
        fill = self._fill_row(rec["fill_id"])
        try:
            if fill is None:
                raise KassaError("bad_receipt", "Налив для чека не найден в журнале")
            old = rec["receipt"]    # повтор печатается с кассиром, записанным в чеке (своей смены)
            receipt = self._build(fill, rec["payment"], (old.cashier, old.cashier_inn) if old else None)
        except KassaError as e:
            self.journal.set_state(rid, ERROR, error=e)
            self.on_event("failed", (rid, rec["pump"], e.text))
            return
        self.journal.set_state(rid, PENDING, receipt=receipt)
        self._send(rid, rec["pump"], receipt)

    def _send(self, rid: int, pump, receipt: Receipt) -> None:
        def job(k):
            if self.journal.get(rid)["state"] != PENDING:   # опоздавшая печать уже закрыла этот чек
                return None
            return k.sell(receipt)

        def done(res: ReceiptResult | None, err: KassaError | None) -> None:
            if err is not None:
                if err.code == "timeout":               # чек мог допечататься: повтор — только после сверки с лентой
                    err = KassaError("timeout", TIMEOUT_TEXT)
                self.journal.set_state(rid, ERROR, error=err)
                self.on_event("failed", (rid, pump, err.text))
            elif res is not None:
                self.journal.set_state(rid, PRINTED, result=res)
                self.on_event("printed", rid)

        def late(res: ReceiptResult | None, err: KassaError | None) -> None:
            """Касса всё же допечатала чек после таймаута — он напечатан, повторять нельзя."""
            if err is None and res is not None and self.journal.get(rid)["state"] in (ERROR, PENDING):
                self.journal.set_state(rid, PRINTED, result=res)
                self.on_event("printed", rid)

        self.service.submit("sell", job, done=done, late=late)

    def no_receipt(self, rid: int) -> None:
        if self.journal.get(rid)["state"] not in (CHOICE, ERROR):
            return
        self.journal.set_state(rid, NO_RECEIPT, decided_by="operator")
        self.on_event("cleared", rid)

    def restore_missing(self) -> list[int]:
        """Наливы с чековым основанием, у которых нет записи о чеке (сбой окна, закрытие программы с событием в
        очереди), — в «не напечатан». Считаются только наливы после первой записи о чеке: до включения кассы чеков
        не было."""
        with self.journal.lock:
            first = self.journal.db.execute("SELECT MIN(fill_id) FROM receipts").fetchone()[0]
            if first is None:
                return []
            cur = self.journal.db.execute(
                "SELECT * FROM fills WHERE id > ? AND id NOT IN (SELECT fill_id FROM receipts WHERE fill_id IS NOT NULL)"
                " ORDER BY id", (first,))
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        out = []
        for f in rows:
            amount = _dec(f.get("amount")) or Decimal(0)
            if f.get("paid") == "0" or not f.get("payment") or amount == 0 or not self.basis_needs_receipt(f["payment"]):
                continue
            out.append(self.journal.add(f["id"], f["pump"], f["payment"], amount, ERROR,
                                        error=KassaError("bad_receipt", MISSING_TEXT)))
        return out

    # ---------- для окна ----------

    def waiting(self, pump: int) -> int | None:
        row = self.journal.waiting(pump)
        return row["id"] if row else None

    def unprinted(self) -> list[dict]:
        return self.journal.unfinished()

    def blocks_z(self) -> bool:
        return bool(self.journal.unfinished())

