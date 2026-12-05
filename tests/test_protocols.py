"""Тесты протоколов по примерам из описаний. Запуск из папки AzsFront: python -m unittest discover tests -v"""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.protocols import iskra as isk  # noqa: E402
from azsfront.protocols import topaz20 as tz  # noqa: E402
from azsfront.protocols.common import ProtocolError, digits, from_digits, money  # noqa: E402
from azsfront.transport import LoopTransport  # noqa: E402

SOH, STX, ETX = b"\x01", b"\x02", b"\x03"


def iskra_raw(body: str, crc: str) -> bytes:
    """Пакет из примера документа: 'SOH 01T STX 0000000000000000 ETX T'."""
    head, data = body.split("|")
    return SOH + head.encode() + STX + data.encode() + ETX + crc.encode()


class Iskra(unittest.TestCase):
    # пары «пакет из раздела 7 описания протокола Искра» — контрольная сумма должна совпасть байт в байт
    EXAMPLES = [
        ("01T|0000000000000000", "T"), ("01T|0010110000000005", "P"), ("02T|0000000000000000", "W"),
        ("02T|0010220000000005", "S"), ("013|0000000000000018", ":"), ("013|E000000000000005", "C"),
        ("011|0001000100000000", "1"), ("011|0001000100000001", "0"), ("01T|0001000100000013", "V"),
        ("02D|0001000025000000", "A"), ("02D|0001000250000001", "@"), ("025|0000000000000000", "6"),
        ("019|0001000000000000", "8"), ("016|0000000000000000", "6"), ("017|0001000090500005", "?"),
    ]

    def test_crc_matches_document(self):
        for body, crc in self.EXAMPLES:
            raw = iskra_raw(body, crc)
            f = isk.Frame.decode(raw)                   # не должно быть ошибки контрольной суммы
            self.assertEqual(f.encode(), raw, body)

    def test_fields(self):
        f = isk.Frame.decode(iskra_raw("01T|0010110000000005", "P"))
        self.assertEqual((f.trk, f.cmd, f.price, f.volume, f.error, f.code), (1, "T", "001011", "000000", "00", "05"))
        self.assertEqual(from_digits(f.price, 2), Decimal("10.11"))

    def test_hex_address(self):
        self.assertEqual(isk.Frame(27, "4").encode()[1:3], b"1B")

    def test_bad_crc(self):
        raw = bytearray(iskra_raw("01T|0000000000000000", "T"))
        raw[-1] ^= 1
        with self.assertRaises(ProtocolError):
            isk.Frame.decode(bytes(raw))


class Topaz20(unittest.TestCase):
    def test_status_request_bytes(self):
        # DEL STX 0x21 ~ 0x31 ~ ETX ETX CS;  CS = (0x21 ^ 0x31 ^ ETX) | 0x40 = 0x53
        self.assertEqual(tz.encode(1, "1"), bytes([0x7F, 0x02, 0x21, 0x5E, 0x31, 0x4E, 0x03, 0x03, 0x53]))

    def test_complement_ranges(self):
        # из таблицы диапазонов: адреса 0x21–0x2F -> 0x5E–0x50, команды 0x31–0x5E -> 0x4E–0x21, данные 0x30 -> 0x4F
        self.assertEqual((tz.comp(0x21), tz.comp(0x2F), tz.comp(0x31), tz.comp(0x5E), tz.comp(0x30)),
                         (0x5E, 0x50, 0x4E, 0x21, 0x4F))

    def test_address_offsets(self):
        self.assertEqual(tz.address_bytes(1), (0x02, 0x21))
        self.assertEqual(tz.address_bytes(15), (0x02, 0x2F))
        self.assertEqual(tz.address_bytes(16), (0x07, 0x21))     # BEL — смещение 15
        self.assertEqual(tz.address_bytes(31), (0x08, 0x21))     # BS — смещение 30
        for n in (1, 15, 16, 47, 225):
            self.assertEqual(tz.decode_request(tz.encode(n, "1"))[0], n)
        with self.assertRaises(ValueError):
            tz.address_bytes(226)

    def test_roundtrip_with_data(self):
        frame = tz.encode(3, "Q", "6150")
        self.assertEqual(tz.decode_request(frame), (3, "Q", b"6150"))

    def test_response_parse(self):
        lt = LoopTransport(lambda _: b"")
        lt.buf = tz.encode_response(b"340")
        self.assertEqual(tz.read_response(lt, 0.1), ("DATA", b"340"))
        lt.buf = tz.encode_response(short=tz.CAN)
        self.assertEqual(tz.read_response(lt, 0.1), ("CAN", b""))
        bad = bytearray(tz.encode_response(b"0"))
        bad[-1] ^= 1
        lt.buf = bytes(bad)
        with self.assertRaises(ProtocolError):
            tz.read_response(lt, 0.1)


class Digits(unittest.TestCase):
    def test_digits(self):
        self.assertEqual(digits(Decimal("61.5"), 4, 2), "6150")
        self.assertEqual(digits(Decimal("105.4"), 4, 1), "1054")      # формат цены 3.1 (цены > 100 ₽)
        self.assertEqual(digits(10, 6, 3), "010000")
        with self.assertRaises(ValueError):
            digits(Decimal("100.00"), 4, 2)

    def test_money_half_up(self):
        # по протоколу: полкопейки и больше — округление вверх (5,03 л × 61,50 = 309,345 -> 309,35)
        self.assertEqual(money(Decimal("5.03") * Decimal("61.50")), Decimal("309.35"))
        self.assertEqual(money(Decimal("309.344")), Decimal("309.34"))


if __name__ == "__main__":
    unittest.main()
