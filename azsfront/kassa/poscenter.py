"""Драйвер кассы Посцентр (Штрих и «Ритейл» с прошивкой Посцентра): COM `Addin.DrvFR` через 32-битного посредника.

Последовательности вызовов, свойства и коды — по «Руководству программиста» драйвера ККТ (Штрих-М, интерфейс
совместим). Посредник — `combridge.ComBridge` (в тестах —
поддельный драйвер с тем же `call`)."""

from __future__ import annotations

import time
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Callable

from ..protocols.common import money
from .base import Kassa
from .combridge import ComBridge
from .model import KassaError, KassaStatus, Receipt, ReceiptKind, ReceiptResult

BAUD_CODES = {2400: 0, 4800: 1, 9600: 2, 19200: 3, 38400: 4, 57600: 5, 115200: 6, 230400: 7, 460800: 8, 921600: 9}
SNO_CODES = {"ОСН": 1, "УСН доход": 2, "УСН доход − расход": 4, "ЕСХН": 16, "ПСН": 32}
SUBJECT_CODES = {"товар": 1, "подакцизный товар": 2, "работа": 3, "услуга": 4, "иной предмет расчёта": 13}
OFFLINE_CODES = {-1, -2, -3, -4, -5, -6, -7, -16, -17, -18}     # нет связи, порт недоступен / занят / не открыт
# «нет бумаги»: 6Bh нет чековой ленты, 6Ch нет контрольной ленты (ККТ), −34 E_NOPAPER (драйвер, WaitForPrinting)
NO_PAPER_CODES = {107, 108, -34}
SHIFT_24H = 78
SHIFT_CLOSED = {61, 22}             # «Смена не открыта» — открыть смену и повторить команду один раз
# Руководство 5.25, «стратегия анализа ошибок»: команда не выполнена, её можно повторить
PRINTING, WAIT_CONTINUE = 80, 88    # 50h «Идёт печать предыдущей команды», 58h «Ожидание команды продолжения печати»
BUSY_TRIES, BUSY_PAUSE = 6, 0.5     # повтор при 50h: 6 раз через 0,5 с (≈3 с — меньше таймаута посредника 15 с)
FD_TRIES, FD_PAUSE = 3, 1.0         # проверка номера ФД после сбоя закрытия чека
# ECRMode, в которых можно пробивать чек: 2 смена открыта, 3 смена > 24 ч, 4 смена закрыта, 8 открыт документ
SELL_MODES = {2, 3, 4, 8}
TAG_CASHIER_LEN = 64                # тег 1021 — не длиннее 64 символов
CASH_REGISTER = 241                 # денежный регистр «наличность в кассе»
BRIDGE_TIMEOUT = 15.0               # меньше таймаута службы кассы (20 с): посредник отвечает раньше службы
DEFAULTS = {"connection": "com", "com_port": 1, "baudrate": 115200, "ip": "", "tcp_port": 7778, "password": 30,
            "byte_timeout": 100, "cashless_summ": 2, "powershell": "",
            "timezone_auto": False, "timezone": 2,           # часовая зона перед открытием смены (тег 1011: 2 — МСК)
            "cashier_position": "",                          # должность кассира в теге 1021: «оператор Иванов И. И.»
            "department_report_before_z": False}             # отчёт по секциям перед Z
# часовая зона (тег 1011 ФФД 1.2): код -> подпись, как в драйвере Штрих
TIME_ZONES = {1: "МСК − 1 (Калининград)", 2: "МСК (Москва)", 3: "МСК + 1 (Самара)", 4: "МСК + 2 (Екатеринбург, Тюмень)",
              5: "МСК + 3 (Омск)", 6: "МСК + 4 (Красноярск, Новосибирск)", 7: "МСК + 5 (Иркутск)",
              8: "МСК + 6 (Якутск)", 9: "МСК + 7 (Владивосток)", 10: "МСК + 8 (Магадан)", 11: "МСК + 9 (Камчатка)"}
SEARCH_BAUDS = (115200, 57600, 38400, 19200, 9600, 4800, 2400)


TOLERANCE = Decimal("0.01")         # сумма позиции может отличаться от «цена × кол-во» не больше чем на 1 коп.
SPLIT_QTY = Decimal("0.001")        # вторая часть разбитой позиции
CENT = Decimal("0.01")
TAG_CASHIER, TAG_CASHIER_INN, TAG_STRING = 1021, 1203, 7
UNKNOWN_TEXT = "Касса не подтвердила чек — проверьте ленту кассы, прежде чем повторять"


def split_line(price: Decimal, qty: Decimal, amount: Decimal) -> list[tuple[Decimal, Decimal, Decimal]]:
    """Позиция (цена, количество, сумма) -> части для FNOperation. По руководству скидка напрямую запрещена: цена
    должна включать скидку, допуск суммы — 1 коп.; не выходит — позиция разбивается на две части."""
    if abs(money(price * qty) - amount) <= TOLERANCE:
        return [(price, qty, amount)]
    p2 = (amount / qty).quantize(CENT, ROUND_HALF_UP)
    if abs(money(p2 * qty) - amount) <= TOLERANCE:
        return [(p2, qty, amount)]
    # часть 1 — цена и сумма с округлением вниз: остаток части 2 тогда всегда больше нуля
    # (amount − ⌊p1·q1⌋ ≥ amount − amount/qty·(qty − 0,001) = amount·0,001/qty > 0)
    q1 = qty - SPLIT_QTY
    p1 = (amount / qty).quantize(CENT, ROUND_DOWN)
    a1 = (p1 * q1).quantize(CENT, ROUND_DOWN)
    a2 = amount - a1
    if q1 <= 0 or p1 <= 0 or a2 <= 0:
        raise KassaError("bad_receipt", f"Позицию {qty} × {price} на {amount} не разложить для кассы")
    return [(p1, q1, a1), ((a2 / SPLIT_QTY).quantize(CENT, ROUND_HALF_UP), SPLIT_QTY, a2)]


class ShiftClosed(KassaError):
    """Команда отклонена: смена не открыта."""


def kassa_error(code: int, text: str) -> KassaError:
    """ResultCode драйвера -> ошибка ядра (спецификация §8)."""
    # 16h (22): в таблице руководства — «Смена не открыта» (ФП), у ФН тот же код — «смена больше 24 часов»
    if code == SHIFT_24H or (code == 22 and "24" in (text or "")):
        return KassaError("shift_24h")
    if code in SHIFT_CLOSED:
        return ShiftClosed("bad_receipt", f"{text} (код {code})" if text else "Смена не открыта")
    if code in OFFLINE_CODES:
        return KassaError("offline", text or "Нет связи с кассой")
    if code in NO_PAPER_CODES:
        return KassaError("no_paper")
    if code == PRINTING:                    # не дождались конца печати: команда не выполнена, повтор безопасен
        return KassaError("offline", f"Касса занята печатью — повторите ({text or 'код 80'})")
    return KassaError("bad_receipt", f"{text} (код {code})" if text else f"Ошибка кассы, код {code}")


class PoscenterKassa(Kassa):
    def __init__(self, params: dict, bridge=None, now: Callable[[], datetime] = datetime.now,
                 sleep: Callable[[float], None] = time.sleep):
        self.p = {**DEFAULTS, **(params or {})}
        self.bridge = bridge if bridge is not None else ComBridge(self.p["powershell"] or None, timeout=BRIDGE_TIMEOUT)
        self.now = now
        self.sleep = sleep
        self._gen = None                # поколение посредника, в котором выполнен Connect

    # ---------- вызов драйвера ----------

    def _bridge_gen(self):
        ensure = getattr(self.bridge, "ensure", None)
        return ensure() if ensure is not None else getattr(self.bridge, "generation", None)

    def _cmd(self, method: str | None = None, set: dict | None = None, get=()) -> dict:
        if self._gen is not None and method != "Connect" and self._bridge_gen() != self._gen:
            self._gen = None            # посредник перезапущен: новый объект драйвера не подключён к ККТ
            self.open()
        args = {"Password": int(self.p["password"]), **(set or {})}
        continued = False
        for attempt in range(BUSY_TRIES + 1):
            r = self.bridge.call(method, args, get)
            if r.error:
                raise KassaError("bad_receipt", f"Драйвер кассы: {r.error} ({method})")
            code = r.result_code if method else 0
            # 58h: бумагу заправили, ККТ ждёт «продолжить печать» — продолжить и повторить команду (один раз)
            if code == WAIT_CONTINUE and method != "ContinuePrint" and not continued:
                continued = True
                self._cmd("ContinuePrint")
                continue
            # 50h: ККТ ещё печатает прошлый документ — команда не выполнена, подождать и повторить
            if code == PRINTING and attempt < BUSY_TRIES:
                self.sleep(BUSY_PAUSE)
                continue
            if code:
                raise kassa_error(code, r.result_text)
            return r.values
        raise kassa_error(r.result_code, r.result_text)       # сюда не доходит: последний повтор выходит выше

    # ---------- связь и состояние ----------

    def open(self) -> None:
        p = self.p
        s = {"Timeout": int(p["byte_timeout"])}
        if p["connection"] == "tcp":
            s.update(ConnectionType=6, IPAddress=str(p["ip"]), TCPPort=int(p["tcp_port"]), UseIPAddress=True)
        else:
            # ComNumber — номер как в Windows (COM3 → 3): проверено журналом с настоящей кассой 04.11.2026
            baud = int(p["baudrate"])
            if baud not in BAUD_CODES:
                raise KassaError("offline", f"Скорость {baud} не поддерживается кассой — выберите из списка")
            s.update(ConnectionType=0, ComNumber=int(p["com_port"]), BaudRate=BAUD_CODES[baud])
        if p.get("timezone_auto"):                      # драйвер сам ставит зону перед открытием смены
            s.update(TimeZoneAutoSetup=True, TimeZoneAutoSetupValue=int(p.get("timezone") or 2))
        self._cmd("Connect", s)
        self._gen = self._bridge_gen()

    def search(self, ports, bauds=SEARCH_BAUDS, progress=None) -> tuple[int, int] | None:
        """«Поиск оборудования»: Connect по каждому COM-порту и скорости; первая ответившая касса — (порт, скорость).
        `progress(текст)` — что сейчас проверяется."""
        for port in ports:
            for baud in bauds:
                if progress is not None:
                    progress(f"COM{port}, {baud}")
                try:
                    self._cmd("Connect", {"Timeout": int(self.p["byte_timeout"]), "ConnectionType": 0,
                                          "ComNumber": int(port), "BaudRate": BAUD_CODES[int(baud)]})
                except KassaError:
                    continue
                self.p.update(connection="com", com_port=int(port), baudrate=int(baud))
                self._gen = self._bridge_gen()
                return int(port), int(baud)
        return None

    def close(self) -> None:
        self.bridge.stop()

    def _mode(self) -> tuple[int, int]:
        v = self._cmd("GetECRStatus", get=["ECRMode", "ECRAdvancedMode"])
        return int(v["ECRMode"] or 0), int(v["ECRAdvancedMode"] or 0)

    def _last_fd(self) -> int:
        return int(self._cmd("FNGetStatus", get=["DocumentNumber"])["DocumentNumber"] or 0)

    def status(self) -> KassaStatus:
        mode, adv = self._mode()
        if adv == 3:                                    # бумагу заправили — допечатать документ
            try:
                self._cmd("ContinuePrint")
                adv = 0
            except KassaError:
                pass                                    # не вышло (бумага снова кончилась) — «нет бумаги», не «нет связи»
        fn = self._cmd("FNGetStatus", get=["FNWarningFlags", "SerialNumber"])
        ses = self._cmd("FNGetCurrentSessionParams", get=["SessionNumber", "ReceiptNumber"])
        cash = self._cmd("GetCashReg", {"RegisterNumber": CASH_REGISTER}, ["ContentsOfCashRegister"])
        return KassaStatus(True, shift_open=mode in (2, 3, 8), shift_no=int(ses["SessionNumber"] or 0),
                           shift_hours=24.0 if mode == 3 else 0.0, receipts_in_shift=int(ses["ReceiptNumber"] or 0),
                           cash=Decimal(str(cash["ContentsOfCashRegister"] or 0)).quantize(Decimal("0.01")),
                           paper=adv not in (1, 2, 3), fn_full=bool(int(fn["FNWarningFlags"] or 0) & 4),
                           model="Посцентр", serial=str(fn["SerialNumber"] or ""))

    # ---------- документы ----------

    def _cashier_tags(self, cashier: str, inn: str) -> None:
        """Кассир в документ: тег 1021 (ФИО) и 1203 (ИНН, если задан), строкой (TagType 7)."""
        position = str(self.p.get("cashier_position") or "").strip()
        name = (f"{position} {cashier}" if position and cashier else cashier)[:TAG_CASHIER_LEN]
        self._cmd("FNSendTag", {"TagNumber": TAG_CASHIER, "TagType": TAG_STRING, "TagValueStr": name})
        if inn:
            self._cmd("FNSendTag", {"TagNumber": TAG_CASHIER_INN, "TagType": TAG_STRING, "TagValueStr": inn})

    def _open_session(self, cashier: str, inn: str) -> None:
        self._cmd("FNBeginOpenSession")
        self._cashier_tags(cashier, inn)
        self._cmd("FNOpenSession")

    def _cancel_quiet(self) -> None:
        try:
            self._cmd("CancelCheck")
        except KassaError:
            pass

    def _fiscal_sign(self, fd: int) -> str:
        try:
            return str(self._cmd("FNFindDocument", {"DocumentNumber": fd}, ["FiscalSignAsString"])
                       ["FiscalSignAsString"] or "")
        except KassaError:
            return ""

    def sell(self, receipt: Receipt) -> ReceiptResult:
        if receipt.kind != ReceiptKind.SELL:
            raise KassaError("not_supported", "Касса Посцентр в этом шаге печатает только чеки прихода")
        if receipt.sno not in SNO_CODES:
            raise KassaError("bad_receipt", f"Система налогообложения «{receipt.sno}» не поддерживается кассой")
        for ln in receipt.lines:
            if ln.subject not in SUBJECT_CODES:
                raise KassaError("bad_receipt", f"«{ln.name}»: признак предмета расчёта «{ln.subject}» не известен")
        parts = [(ln, part) for ln in receipt.lines for part in split_line(ln.price, ln.qty, ln.amount)]
        mode, adv = self._mode()
        if mode not in SELL_MODES:                      # печать отчёта, тестовый прогон, блокировка и т. п.
            raise KassaError("bad_receipt", f"Касса не готова к чеку (режим {mode}) — дождитесь конца печати "
                                            "или посмотрите режим в «Тесте драйвера»")
        if adv == 3:                                    # прошлый документ ждёт продолжения печати
            self._cmd("ContinuePrint")
        if mode == 8:                                   # открытый чек от прошлого сбоя — не фискализирован
            self._cmd("CancelCheck")
        elif mode == 3:
            raise KassaError("shift_24h")
        elif mode == 4:
            self._open_session(receipt.cashier, receipt.cashier_inn)
        before = self._last_fd()
        try:
            for ln, (price, qty, amount) in parts:
                self._cmd("FNOperation", {
                    "CheckType": 1, "Price": price, "Quantity": qty, "Summ1Enabled": True, "Summ1": amount,
                    "TaxValueEnabled": False, "Tax1": int(ln.tax_group), "Department": int(ln.section),
                    "PaymentTypeSign": ln.pay_method.tag, "PaymentItemSign": SUBJECT_CODES[ln.subject],
                    "StringForPrinting": ln.name})
            self._cashier_tags(receipt.cashier, receipt.cashier_inn)
        except KassaError:
            self._cancel_quiet()
            raise
        cash = sum((pay.amount for pay in receipt.payments if pay.kind == "cash"), Decimal(0))
        cashless = sum((pay.amount for pay in receipt.payments if pay.kind != "cash"), Decimal(0))
        close: dict = {f"Summ{i}": 0 for i in range(1, 17)}
        close["Summ1"] = cash if cash else 0
        if cashless:
            close[f"Summ{int(self.p['cashless_summ'])}"] = cashless
        close.update({f"TaxValue{i}": 0 for i in range(1, 13)})
        close.update(RoundingSumm=0, TaxType=SNO_CODES[receipt.sno], StringForPrinting="")
        try:
            v = self._cmd("FNCloseCheckEx4", close, ["Change", "DocumentNumber", "FiscalSignAsString"])
            fd, fp = int(v["DocumentNumber"] or 0), str(v["FiscalSignAsString"] or "")
            change = money(Decimal(str(v["Change"] or 0)))
        except KassaError as e:
            now_fd = None
            for i in range(FD_TRIES):                   # связь могла моргнуть — спросить номер ФД ещё раз
                try:
                    now_fd = self._last_fd()
                    break
                except KassaError:
                    if i + 1 < FD_TRIES:
                        self.sleep(FD_PAUSE)
            if now_fd is None:                          # исход неизвестен: повтор — только после сверки с лентой
                raise KassaError("timeout", UNKNOWN_TEXT) from e
            if now_fd <= before:                        # документ в ФН не закрыт — снять открытый чек
                self._cancel_quiet()
                raise
            fd, fp, change = now_fd, self._fiscal_sign(now_fd), receipt.change    # чек закрыт в ФН: не повторять
        try:                                            # чек уже в ФН — любой сбой дальше не делает его ошибкой
            ses = self._cmd("FNGetCurrentSessionParams", get=["SessionNumber", "ReceiptNumber"])
            shift, number = int(ses["SessionNumber"] or 0), int(ses["ReceiptNumber"] or 0)
        except KassaError:
            shift, number = 0, 0
        lines = ["КАССОВЫЙ ЧЕК / ПРИХОД (Посцентр)"]
        for ln, (price, qty, amount) in parts:
            lines += [ln.name, f"  {price} × {qty} {ln.unit}", f"  = {money(amount)}"]
        lines.append(f"ИТОГ {money(receipt.total)}")
        if cash:
            lines.append(f"НАЛИЧНЫМИ {money(cash)}")
        if cashless:
            lines.append(f"БЕЗНАЛИЧНЫМИ {money(cashless)}")
        if change > 0:
            lines.append(f"СДАЧА {change}")
        lines += [f"Кассир {receipt.cashier}" + (f" ИНН {receipt.cashier_inn}" if receipt.cashier_inn else ""),
                  f"СМЕНА {shift}  ЧЕК {number}", f"ФД {fd}  ФП {fp}"]
        return ReceiptResult(fd, fp, shift, number, self.now().isoformat(timespec="seconds"), "\n".join(lines))

    def _doc(self, title: str, fd: int | None = None) -> ReceiptResult:
        fd = self._last_fd() if fd is None else fd
        shift = int(self._cmd("FNGetCurrentSessionParams", get=["SessionNumber"])["SessionNumber"] or 0)
        return ReceiptResult(fd, "", shift, 0, self.now().isoformat(timespec="seconds"),
                             f"{title}\nСМЕНА {shift}" + (f"  ФД {fd}" if fd else ""))

    def _with_shift(self, fn, cashier: str, inn: str):
        """Команда, которой нужна открытая смена: «смена не открыта» — открыть и повторить один раз."""
        try:
            return fn()
        except ShiftClosed:
            self._open_session(cashier, inn)
            return fn()

    def open_shift(self, cashier: str, inn: str) -> ReceiptResult:
        self._open_session(cashier, inn)
        return self._doc("ОТЧЁТ ОБ ОТКРЫТИИ СМЕНЫ")

    def close_shift(self, cashier: str, inn: str) -> ReceiptResult:
        if self.p.get("department_report_before_z"):
            self._cmd("PrintDepartmentReport")          # отчёт по секциям перед Z
        self._cmd("FNBeginCloseSession")
        self._cashier_tags(cashier, inn)
        self._cmd("FNCloseSession")
        return self._doc("ОТЧЁТ О ЗАКРЫТИИ СМЕНЫ (Z)")

    def report_x(self, cashier: str, inn: str) -> ReceiptResult:
        self._cmd("PrintReportWithoutCleaning")
        return self._doc("X-ОТЧЁТ", fd=0)

    def cash_in(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult:
        self._with_shift(lambda: self._cmd("CashIncome", {"Summ1": Decimal(amount)}), cashier, inn)
        return self._doc(f"ВНЕСЕНИЕ {money(Decimal(amount))}")

    def cash_out(self, amount: Decimal, cashier: str, inn: str) -> ReceiptResult:
        self._with_shift(lambda: self._cmd("CashOutcome", {"Summ1": Decimal(amount)}), cashier, inn)
        return self._doc(f"ВЫПЛАТА {money(Decimal(amount))}")

    def cancel_receipt(self) -> None:
        self._cmd("CancelCheck")
