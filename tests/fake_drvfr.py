"""Поддельный драйвер Addin.DrvFR для тестов PoscenterKassa: тот же вызов, что у ComBridge, — call(method, set, get) ->
BridgeReply. Поведение — по «Руководству программиста» драйвера ККТ 5.25 (режимы ECRMode, номер ФД, смена, бумага)."""

from __future__ import annotations

from decimal import Decimal

from azsfront.kassa.combridge import BridgeReply

D = Decimal


class FakeDrvFR:
    def __init__(self, mode: int = 2):
        self.props: dict = {}
        self.calls: list[tuple[str | None, dict]] = []
        self.mode = mode                    # ECRMode: 2 смена открыта, 3 > 24 ч, 4 закрыта, 8 открыт документ
        self.advanced = 0                   # ECRAdvancedMode: 1/2 нет бумаги, 3 ждёт продолжения печати
        self.fd = 100                       # номер последнего ФД
        self.session = 7
        self.receipt_no = 0
        self.cash = D("1500.00")
        self.warn = 0                       # FNWarningFlags
        self.lines: list[dict] = []
        self.tags: list[tuple[int, str]] = []
        self.stopped = False
        self.generation = 1                 # как у ComBridge: растёт при перезапуске посредника
        self._fail: dict = {}
        self.sleeps: list[float] = []       # паузы драйвера кассы (sleep подменён — тесты не ждут)

    # ---------- управление тестом ----------

    def fail(self, method: str, code: int, text: str = "ошибка", grow_fd: bool = False, advanced: int | None = None,
             times: int = 1):
        """Следующие `times` вызовов `method` отвечают кодом `code`; grow_fd — документ при этом всё же закрылся в ФН."""
        self._fail[method] = [(code, text, grow_fd, advanced)] * times

    def methods(self) -> list[str]:
        return [m for m, _ in self.calls if m]

    def set_of(self, method: str, n: int = 0) -> dict:
        return [s for m, s in self.calls if m == method][n]

    def stop(self) -> None:
        self.stopped = True

    # ---------- драйвер ----------

    def call(self, method=None, set=None, get=()) -> BridgeReply:
        set = dict(set or {})
        self.props.update(set)
        self.calls.append((method, set))
        code, text = 0, ""
        if method in self._fail:
            code, text, grow, adv = self._fail[method].pop(0)
            if not self._fail[method]:
                del self._fail[method]
            if grow:
                self._close_check()
            if adv is not None:
                self.advanced = adv
        elif method is not None:
            handler = getattr(self, "m_" + method, None)
            if handler is None:
                return BridgeReply(None, 0, "", {}, f"Unknown name {method}")
            res = handler()
            if res:
                code, text = res
        values = {name: self.props.get(name) for name in get}
        return BridgeReply(code if method else None, code, text, values, None)

    def m_Connect(self):
        pass

    def m_GetECRStatus(self):
        self.props.update(ECRMode=self.mode, ECRAdvancedMode=self.advanced)

    def m_FNGetStatus(self):
        self.props.update(DocumentNumber=self.fd, FNWarningFlags=self.warn, SerialNumber="9999078902017891")

    def m_FNGetCurrentSessionParams(self):
        self.props.update(SessionNumber=self.session, ReceiptNumber=self.receipt_no)

    def m_GetCashReg(self):
        assert self.props.get("RegisterNumber") == 241
        self.props["ContentsOfCashRegister"] = float(self.cash)

    def m_ContinuePrint(self):
        self.advanced = 0

    def m_CancelCheck(self):
        if self.mode == 8:
            self.mode = 2
        self.lines.clear()
        self.tags.clear()

    def m_FNOperation(self):
        if self.mode not in (2, 8):
            return 61, "Смена не открыта – операция невозможна"
        self.mode = 8
        p = self.props
        self.lines.append({k: p.get(k) for k in ("CheckType", "Price", "Quantity", "Summ1", "Summ1Enabled",
                                                 "TaxValueEnabled", "Tax1", "Department", "PaymentTypeSign",
                                                 "PaymentItemSign", "StringForPrinting")})

    def m_FNSendTag(self):
        self.tags.append((self.props.get("TagNumber"), self.props.get("TagValueStr")))

    def _close_check(self):
        total = sum((D(str(ln["Summ1"])) for ln in self.lines), D(0))
        paid = sum((D(str(self.props.get(f"Summ{i}") or 0)) for i in range(1, 17)), D(0))
        self.fd += 1
        self.receipt_no += 1
        self.mode = 2
        self.cash += D(str(self.props.get("Summ1") or 0)) - max(D(0), paid - total)
        self.props.update(Change=float(max(D(0), paid - total)), DocumentNumber=self.fd,
                          FiscalSignAsString="1234567890")
        self.lines.clear()
        return total, paid

    def m_FNCloseCheckEx4(self):
        if self.mode != 8:
            return 74, "Открыт чек - операция невозможна"
        total = sum((D(str(ln["Summ1"])) for ln in self.lines), D(0))
        paid = sum((D(str(self.props.get(f"Summ{i}") or 0)) for i in range(1, 17)), D(0))
        if paid < total:
            return 69, "Сумма всех типов оплаты меньше итога чека"
        self._close_check()

    def m_FNFindDocument(self):
        self.props["FiscalSignAsString"] = "5555555555"

    def m_FNBeginOpenSession(self):
        if self.mode not in (4,):
            return 21, "Смена уже открыта"

    def m_FNOpenSession(self):
        self.mode = 2
        self.session += 1
        self.receipt_no = 0
        self.fd += 1

    def m_FNBeginCloseSession(self):
        if self.mode not in (2, 3):
            return 22, "Смена не открыта"

    def m_FNCloseSession(self):
        self.mode = 4
        self.fd += 1

    def m_PrintDepartmentReport(self):
        pass

    def m_PrintReportWithoutCleaning(self):
        pass

    def m_CashIncome(self):
        self.cash += D(str(self.props["Summ1"]))
        self.fd += 1

    def m_CashOutcome(self):
        if D(str(self.props["Summ1"])) > self.cash:
            return 70, "Не хватает наличности в кассе"
        self.cash -= D(str(self.props["Summ1"]))
        self.fd += 1
