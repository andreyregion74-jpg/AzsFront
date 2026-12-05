"""Протокол «Ливны»: пакеты из журнала обмена с настоящей АЗС, драйвер против имитатора КУП, налив 15 л."""

import re
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.emulator import LivnyEmulator, make_emulator  # noqa: E402
from azsfront.protocols import livny as lv  # noqa: E402
from azsfront.protocols.common import LineSettings, PresetKind, ProtocolError, Rejected, State  # noqa: E402
from azsfront.transport import LoopTransport  # noqa: E402

LOG_SAMPLE = Path(__file__).resolve().parent / "data" / "livny_sample.log"   # выборка живого журнала обмена


def hx(s: str) -> bytes:
    return bytes.fromhex(s)


class Packets(unittest.TestCase):
    """Байты запросов и ответов — ровно как в журнале обмена 2019-10-19 (проверено на настоящей Ливенке)."""

    def test_requests_from_log(self):
        cases = [
            (4, "S", "", "480453E445"), (2, "S", "", "480253E245"), (4, "C", "", "480443D445"),
            (4, "D", "", "480444D545"), (4, "U", "", "480455E645"), (1, "s", "", "4801730145"),
            (4, "u", "", "4804750645"), (4, "d", "03000", "4804643033303030E845"),
            (4, "d", "01500", "4804643031353030EB45"), (1, "c", "6110", "48016336313130B945"),
        ]
        for addr, cmd, data, raw in cases:
            self.assertEqual(lv.encode_request(addr, cmd, data), hx(raw), (addr, cmd, data))
            r = lv.Request.decode(hx(raw))
            self.assertEqual((r.addr, r.cmd, r.data), (addr, cmd, data))

    def test_totalizer_answer(self):
        a = lv.Answer.decode(hx("414824538137393238343536393745"))
        self.assertEqual((a.addr, a.cmd, a.state, a.data), (4, "S", 0x81, "79284569"))
        self.assertEqual(lv.Answer(4, "S", 0x81, "79284569").encode(), hx("414824538137393238343536393745"))

    def test_price_volume_money_answers(self):
        p = lv.Answer.decode(hx("4148244391353839305B45"))
        self.assertEqual((p.cmd, p.state, p.data), ("C", 0x91, "5890"))
        v = lv.Answer.decode(hx("41482444B0303030303030C545"))
        self.assertEqual((v.cmd, v.state, v.data), ("D", 0xB0, "000000"))

    def test_bad_checksum_and_framing(self):
        good = bytearray(hx("4148244391353839305B45"))
        bad = bytearray(good)
        bad[-2] ^= 1
        with self.assertRaisesRegex(ProtocolError, "контрольная"):
            lv.Answer.decode(bytes(bad))
        bad = bytearray(good)
        bad[-1] = 0x46
        with self.assertRaisesRegex(ProtocolError, "стопового"):
            lv.Answer.decode(bytes(bad))
        with self.assertRaisesRegex(ProtocolError, "подтверждения"):
            lv.Answer.decode(b"\x42" + bytes(good[1:]))
        with self.assertRaisesRegex(ProtocolError, "длина"):
            lv.Answer.decode(bytes(good[:-3]) + b"\x45")
        with self.assertRaises(ProtocolError):
            lv.Request.decode(hx("4804750745"))

    def test_state_bits(self):
        self.assertIn("NOZZLE_UP", lv.state_text(0x91))
        self.assertIn("TURN_ON_PUMP", lv.state_text(0xB2))
        self.assertIn("STOPPED", lv.state_text(0x88))

    def test_log_sample_parses(self):
        """Все запросы и ответы выборки живого журнала разбираются нашим кодом и сходятся по КС."""
        path = LOG_SAMPLE
        last_req = None
        reads = writes = noise = 0
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                m = re.search(r"Livny ([IO]): ([0-9A-F]+)$", line.strip())
                if not m:
                    continue
                raw = hx(m.group(2))
                if m.group(1) == "O":
                    last_req = lv.Request.decode(raw)
                    self.assertEqual(last_req.encode(), raw)
                    continue
                self.assertTrue(last_req is not None and raw.startswith(last_req.encode()))   # эхо запроса
                body = raw[len(last_req.encode()):]
                if last_req.cmd in lv.READ_LEN:
                    try:
                        ans = lv.Answer.decode(body[:lv.answer_len(last_req.cmd)])
                    except ProtocolError:
                        noise += 1                  # помеха на линии: в живом журнале такие пакеты есть (≈1 на 60 тыс.)
                        continue
                    self.assertEqual((ans.addr, ans.cmd), (last_req.addr, last_req.cmd))
                    reads += 1
                else:
                    self.assertEqual(body[0], lv.ACK)
                    writes += 1
        self.assertGreater(reads, 300)
        self.assertGreater(writes, 3)
        self.assertLessEqual(noise, 2)                  # в выборке один битый пакет — помеха на линии


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class DriverVsEmulator(unittest.TestCase):
    def setUp(self, echo=True):
        self.clock = Clock()
        self.emu = make_emulator("livny", [1, 2, 3, 4, 5], clock=self.clock, echo=echo)
        for n in self.emu.nozzles.values():
            n.flow = Decimal(5)
            n.price = Decimal("58.90")
        self.t = LoopTransport(self.emu.handle)
        self.sent: list[bytes] = []
        self.t.log = lambda d, b: self.sent.append(b) if d == "->" else None
        self.s = LineSettings(protocol="livny", port="emulator", baudrate=4800, bytesize=8, parity="N", stopbits=1,
                              retries=1, extra={"livny_echo": echo})
        self.drv = lv.Livny(self.t, self.s)

    def advance(self, seconds: float, step: float = 0.25):
        for _ in range(int(seconds / step)):
            self.clock.t += step
            self.emu.tick()

    def test_idle_poll_and_totals(self):
        ns = self.drv.poll(4)
        self.assertEqual((ns.state, ns.price, ns.nozzle_up), (State.IDLE, Decimal("58.90"), False))
        self.assertEqual(self.drv.totals(4).volume, self.emu.nozzles[4].total_l)
        self.emu.lift(4)
        self.assertEqual(self.drv.poll(4).state, State.CALLING)

    def test_fill_15_liters(self):
        """Заказ 15,00 л по 58,90 — как в журнале: d 01500 + u, налив после снятия крана, итог ровно на дозе."""
        before = self.emu.nozzles[4].total_l
        self.drv.preset(4, PresetKind.VOLUME, Decimal("15"), Decimal("58.90"))
        sent = [b.hex().upper() for b in self.sent]
        self.assertIn("4804643031353030EB45", sent)         # доза — байт в байт как в живом журнале
        self.assertIn("4804750645", sent)                   # «продолжить» = пуск
        self.assertEqual(self.sent[-1], lv.encode_request(4, "u"))
        self.emu.lift(4)
        seen = [self.drv.poll(4).state]
        self.assertEqual(seen[0], State.AUTHORIZED)         # B0: доза принята, насос ещё не пущен
        self.advance(2.5)
        ns = self.drv.poll(4)
        self.assertEqual(ns.state, State.FUELING)
        self.assertTrue(ns.nozzle_up)
        self.advance(1.5)
        ns = self.drv.poll(4)
        self.assertGreater(ns.volume, 0)
        self.assertLess(ns.volume, Decimal("15"))
        self.assertEqual(ns.amount, (ns.volume * Decimal("58.90")).quantize(Decimal("0.01")))
        self.advance(10)
        ns = self.drv.poll(4)
        self.assertEqual(ns.state, State.FINISHED)
        self.assertEqual(ns.volume, Decimal("15.00"))
        res = self.drv.finish(4)
        self.assertEqual((res.volume, res.amount, res.price), (Decimal("15.00"), Decimal("883.50"), Decimal("58.90")))
        self.assertEqual(self.drv.totals(4).volume, before + Decimal("15.00"))
        self.emu.hang(4)
        self.assertEqual(self.drv.poll(4).state, State.IDLE)
        self.assertNotIn(4, self.drv.presets)

    def test_state_bytes_follow_log(self):
        """Коды состояния по журналу: 01 → 91 → B0 → B2 → 91 → 81."""
        em = self.emu
        n = em.nozzles[4]
        self.assertEqual(em.state_byte(n), 0x01)
        em.lift(4)
        self.assertEqual(em.state_byte(n) & 0x7F, 0x11)
        self.drv.preset(4, PresetKind.VOLUME, Decimal("2"), Decimal("58.90"))
        self.assertEqual(em.state_byte(n), 0xB0)
        self.advance(2.5)
        self.assertEqual(em.state_byte(n), 0xB2)
        self.advance(5)
        self.assertEqual(em.state_byte(n), 0x91)
        em.hang(4)
        self.assertEqual(em.state_byte(n), 0x81)
        self.advance(100)
        self.assertEqual(em.state_byte(n), 0x01)

    def test_money_dose(self):
        self.drv.preset(2, PresetKind.MONEY, Decimal("150"), Decimal("58.90"))
        self.emu.lift(2)
        self.advance(20)
        res = self.drv.finish(2)
        self.assertEqual(res.volume, Decimal("2.54"))                # 150 / 58,90 вниз до сотых
        self.assertLessEqual(res.amount, Decimal("150.00"))

    def test_price_change_sent_before_dose(self):
        self.drv.preset(1, PresetKind.VOLUME, Decimal("20"), Decimal("61.10"))
        self.assertIn(lv.encode_request(1, "c", "6110"), self.sent)
        self.assertEqual(self.emu.nozzles[1].price, Decimal("61.10"))
        self.assertLess(self.sent.index(lv.encode_request(1, "c", "6110")),
                        self.sent.index(lv.encode_request(1, "d", "02000")))

    def test_price_over_99_99_refused_before_any_write(self):
        """180,10 ₽ не помещается («8010» — обрезалась бы старшая цифра) — мы отказываем и ничего не пишем."""
        with self.assertRaisesRegex(Rejected, "не помещается"):
            self.drv.preset(4, PresetKind.VOLUME, Decimal("15"), Decimal("180.10"))
        self.assertNotIn(b"d", [b[2:3] for b in self.sent if len(b) > 2 and b[2:3] in (b"c", b"d", b"u")])
        self.assertEqual(self.emu.nozzles[4].price, Decimal("58.90"))
        self.assertNotIn(4, self.drv.presets)

    def test_stop_hang_and_resume(self):
        self.drv.preset(3, PresetKind.VOLUME, Decimal("10"), Decimal("58.90"))
        self.emu.lift(3)
        self.advance(3.5)
        self.drv.stop(3)
        ns = self.drv.poll(3)
        self.assertEqual(ns.state, State.STOPPED)
        vol = ns.volume
        self.assertGreater(vol, 0)
        self.assertEqual(self.emu.state_byte(self.emu.nozzles[3]) & 0x0B, 0x08)    # STOPPED без насоса
        self.advance(2)
        self.assertEqual(self.drv.poll(3).volume, vol)             # стоит
        self.drv.resume(3)
        self.advance(10)
        self.assertEqual(self.drv.finish(3).volume, Decimal("10.00"))

    def test_finish_clears_stopped_state(self):
        """Живой журнал: после «END OF FILLING» нужно послать 's', и рукав выходит из 88 в 81. Без этого он висел бы вечно."""
        self.drv.preset(5, PresetKind.VOLUME, Decimal("10"), Decimal("58.90"))
        self.emu.lift(5)
        self.advance(3.5)
        self.emu.hang(5)
        self.assertEqual(self.drv.poll(5).state, State.STOPPED)
        self.assertEqual(self.emu.state_byte(self.emu.nozzles[5]) & 0x7F, 0x08)         # 88
        res = self.drv.finish(5)
        self.assertGreater(res.volume, 0)
        self.assertEqual(self.emu.state_byte(self.emu.nozzles[5]) & 0x7F, 0x01)         # 81: свободен
        self.assertEqual(self.drv.poll(5).state, State.IDLE)

    def test_hang_during_fill_stops(self):
        self.drv.preset(5, PresetKind.VOLUME, Decimal("10"), Decimal("58.90"))
        self.emu.lift(5)
        self.advance(3.5)
        self.emu.hang(5)
        ns = self.drv.poll(5)
        self.assertEqual(ns.state, State.STOPPED)
        self.assertFalse(ns.nozzle_up)

    def test_cancel_clears_dose(self):
        self.drv.preset(4, PresetKind.VOLUME, Decimal("5"), Decimal("58.90"))
        self.drv.cancel(4)
        self.emu.lift(4)
        self.advance(5)
        self.assertEqual(self.drv.poll(4).state, State.CALLING)
        self.assertEqual(self.emu.nozzles[4].dispensed, 0)

    def test_busy_preset_rejected(self):
        self.drv.preset(4, PresetKind.VOLUME, Decimal("10"), Decimal("58.90"))
        self.emu.lift(4)
        self.advance(3.5)
        with self.assertRaises(Rejected):
            self.drv.preset(4, PresetKind.VOLUME, Decimal("5"), Decimal("58.90"))

    def test_finish_while_fueling_refused(self):
        self.drv.preset(4, PresetKind.VOLUME, Decimal("10"), Decimal("58.90"))
        self.emu.lift(4)
        self.advance(3.5)
        with self.assertRaises(Rejected):
            self.drv.finish(4)

    def test_memory_cells(self):
        self.drv.write_memory(4, "eeprom", 0x10, 0xAB)
        self.assertEqual(self.drv.read_memory(4, "eeprom", 0x10), 0xAB)
        self.assertEqual(self.drv.read_memory(4, "ram", 0x10), 0)

    def test_no_answer_is_offline(self):
        ns = self.drv.poll(9)                           # такого адреса нет — колонка молчит
        self.assertEqual(ns.state, State.OFFLINE)


class NoEcho(DriverVsEmulator):
    """То же без токовой петли: эхо запроса не приходит."""

    def setUp(self):
        super().setUp(echo=False)


class EmulatorBytes(unittest.TestCase):
    def test_emulator_answers_like_log(self):
        emu = LivnyEmulator([4], clock=Clock())
        emu.nozzles[4].price = Decimal("58.90")
        emu.nozzles[4].total_l = Decimal("792845.69")
        out = emu.handle(hx("480453E445"))
        self.assertTrue(out.startswith(hx("480453E445")))                       # эхо
        a = lv.Answer.decode(out[5:])
        self.assertEqual((a.addr, a.cmd, a.data, a.state), (4, "S", "79284569", 0x01))
        c = emu.handle(hx("480443D445"))
        self.assertEqual(lv.Answer.decode(c[5:]).data, "5890")

    def test_bad_request_is_silent(self):
        emu = LivnyEmulator([4], clock=Clock())
        self.assertEqual(emu.handle(hx("480453E545")), b"")


if __name__ == "__main__":
    unittest.main()
