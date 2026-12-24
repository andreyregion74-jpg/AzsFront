"""CCNET: кадры байт в байт, CRC, разбор ответов, таблица купюр, драйвер на поддельной линии."""

import unittest
from decimal import Decimal

from azsfront.cashin import ccnet
from azsfront.cashin.model import AcceptorError
from azsfront.transport import Transport

FRAMES = {                                  # спецификация, раздел 3
    "00": "02 03 06 00 C2 82", "FF": "02 03 06 FF BA 8D", "30": "02 03 06 30 41 B3", "31": "02 03 06 31 C8 A2",
    "33": "02 03 06 33 DA 81", "34000000000000": "02 03 0C 34 00 00 00 00 00 00 17 0C", "35": "02 03 06 35 EC E4",
    "36": "02 03 06 36 77 D6", "37": "02 03 06 37 FE C7", "41": "02 03 06 41 4F D1", "14": "02 03 06 14 67 D4",
    "8004": "02 03 07 80 04 A8 75", "8104": "02 03 07 81 04 70 6C"}


class FakeLine(Transport):
    """Линия с заранее заданными ответами: на каждый запрос — следующий ответ."""

    def __init__(self, *answers: bytes):
        super().__init__()
        self.answers, self.sent, self.buf = list(answers), [], b""

    def write(self, data):
        self.sent.append(data)
        if data != ccnet.ACK_FRAME and self.answers:
            self.buf += self.answers.pop(0)

    def read(self, n, timeout):
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def flush_input(self):
        self.buf = b""


def table(*items) -> bytes:
    data = bytearray(120)
    for i, mantissa, cur, exp in items:
        data[i * 5:i * 5 + 5] = bytes([mantissa]) + cur + bytes([exp])
    return bytes(data)


class FrameTest(unittest.TestCase):
    def test_reference_frames(self):
        for data, want in FRAMES.items():
            with self.subTest(data):
                raw = bytes.fromhex(want)
                self.assertEqual(ccnet.frame(bytes.fromhex(data)), raw)
                self.assertEqual(ccnet.unframe(raw), bytes.fromhex(data))

    def test_bad_crc_and_short(self):
        raw = bytearray(ccnet.frame(b"\x14"))
        raw[-1] ^= 1
        for bad in (bytes(raw), ccnet.frame(b"\x14")[:-1], b"\x02\x03\x02", b""):
            with self.subTest(bad), self.assertRaises(AcceptorError) as c:
                ccnet.unframe(bad)
            self.assertEqual(c.exception.code, "bad_frame")

    def test_split_stream(self):
        buf = bytearray(b"\xFF\x00" + ccnet.frame(b"\x33") + ccnet.frame(b"\x35")[:4])
        self.assertEqual(ccnet.split_frame(buf), ccnet.frame(b"\x33"))
        self.assertIsNone(ccnet.split_frame(buf))
        buf += ccnet.frame(b"\x35")[4:]
        self.assertEqual(ccnet.split_frame(buf), ccnet.frame(b"\x35"))

    def test_mask_high_types_first_with_escrow(self):
        self.assertEqual(ccnet.type_mask([0, 9, 23]), bytes.fromhex("800201800201"))
        self.assertEqual(ccnet.type_mask([]), bytes(6))

    def test_table(self):
        got = ccnet.parse_table(table((2, 5, b"RUS", 1), (4, 5, b"RUS", 2), (12, 5, b"RUS", 2), (7, 2, b"RUS", 3)))
        self.assertEqual({k: v.amount for k, v in got.items()},
                         {2: Decimal(50), 4: Decimal(500), 7: Decimal(2000), 12: Decimal(500)})
        self.assertEqual(got[4].currency, "RUS")

    def test_table_garbage(self):
        with self.assertRaises(AcceptorError):
            ccnet.parse_table(b"\x00" * 10)
        self.assertEqual(ccnet.parse_table(table((0, 5, b"RUS", 200))), {})     # невозможная степень — не купюра


class DriverTest(unittest.TestCase):
    def test_poll_acks_answer(self):
        line = FakeLine(ccnet.frame(b"\x80\x04"))
        ev = ccnet.CcnetAcceptor(line).poll()
        self.assertEqual((ev.code, ev.data), (0x80, 4))
        self.assertEqual(line.sent, [ccnet.frame(b"\x33"), ccnet.ACK_FRAME])

    def test_garbage_before_answer(self):
        self.assertEqual(ccnet.CcnetAcceptor(FakeLine(b"\x00\xFF" + ccnet.frame(b"\x14"))).poll().code, 0x14)

    def test_command_ack_not_acked_back(self):
        line = FakeLine(ccnet.frame(b"\x00"))
        ccnet.CcnetAcceptor(line).stack()
        self.assertEqual(line.sent, [ccnet.frame(b"\x35")])

    def test_command_refused(self):
        for answer in (b"\xFF", b"\x30", b"\x14"):
            with self.subTest(answer), self.assertRaises(AcceptorError) as c:
                ccnet.CcnetAcceptor(FakeLine(ccnet.frame(answer))).stack()
            self.assertEqual(c.exception.code, "nak")

    def test_no_answer_and_broken_answer(self):
        with self.assertRaises(AcceptorError) as c:
            ccnet.CcnetAcceptor(FakeLine()).poll()
        self.assertEqual(c.exception.code, "offline")
        line = FakeLine(ccnet.frame(b"\x14")[:-2])
        with self.assertRaises(AcceptorError) as c:
            ccnet.CcnetAcceptor(line).poll()
        self.assertEqual(c.exception.code, "bad_frame")
        self.assertNotIn(ccnet.ACK_FRAME, line.sent)        # битый ответ не подтверждаем — приёмник повторит

    def test_port_error_is_acceptor_error(self):
        line = FakeLine()
        line.write = lambda data: (_ for _ in ()).throw(OSError("порт пропал"))
        with self.assertRaises(AcceptorError) as c:
            ccnet.CcnetAcceptor(line).poll()
        self.assertEqual(c.exception.code, "offline")

    def test_identify(self):
        line = FakeLine(ccnet.frame(b"SM-RU1353      " + b"41K123456789" + bytes(7)))
        self.assertEqual(ccnet.CcnetAcceptor(line).identify(), ("SM-RU1353", "41K123456789"))


if __name__ == "__main__":
    unittest.main()
