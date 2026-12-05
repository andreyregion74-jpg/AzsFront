"""Строка сообщений: доска и правила станции."""

import sys
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from azsfront.controller import Journal, Order, Station, default_config  # noqa: E402
from azsfront.messages import Level, MessageBoard, check_station  # noqa: E402
from azsfront.protocols.common import FillResult, NozzleStatus, PresetKind, ProtocolError, State  # noqa: E402

_journals: list = []                    # закрываются после модуля — без ResourceWarning в выводе


def _journal(path: str = ":memory:") -> Journal:
    j = Journal(path)
    _journals.append(j)
    return j


def tearDownModule():
    while _journals:
        _journals.pop().close()



class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make():
    cfg = default_config()
    cfg["workstation"] = {"start_mode": "confirm"}
    st = Station(cfg, _journal(), clock=Clock())
    for line in st.lines:
        line.open()
    st.poll_once()
    return st


def keys(board, now=0):
    return [m.key for m in board.active(now)]


def check(board, st, minutes=10):
    check_station(board, st, datetime.now(), 0.0, minutes)


class Board(unittest.TestCase):
    def test_red_yellow_grey_stay_green_expires(self):
        b = MessageBoard()
        b.post("g", Level.GREEN, "зелёное", now=0)
        b.post("s", Level.GREY, "серое", now=0)
        b.post("y", Level.YELLOW, "жёлтое", now=0)
        b.post("r", Level.RED, "красное", now=0)
        self.assertEqual(keys(b, 5), ["r", "y", "s", "g"])         # красные, жёлтые, серые, зелёные
        self.assertEqual(keys(b, 11), ["r", "y", "s"])
        self.assertIn("g", [m.key for m in b.history()])

    def test_ttl_makes_yellow_expire(self):
        b = MessageBoard()
        b.post("y", Level.YELLOW, "один раз", now=0, ttl=10)
        self.assertEqual(keys(b, 9), ["y"])
        self.assertEqual(keys(b, 11), [])

    def test_rotation_counter(self):
        b = MessageBoard()
        for i in range(3):
            b.post(f"r{i}", Level.RED, f"#{i + 1}", now=0)
        for now, n in ((0, 1), (5, 2), (15, 1)):
            m, num, total = b.current(now)
            self.assertEqual((m.text, num, total), (f"#{n}", n, 3))

    def test_same_key_updates(self):
        b = MessageBoard()
        b.post("k", Level.RED, "старый", now=0)
        b.post("k", Level.RED, "новый", now=3)
        act = b.active(4)
        self.assertEqual([m.text for m in act], ["новый"])
        self.assertEqual(act[0].since, 0)

    def test_reposted_green_reappears_after_expiry(self):
        b = MessageBoard()
        b.post("y", Level.GREEN, "зелёное", now=0)
        self.assertEqual(keys(b, 11), [])
        b.post("y", Level.GREEN, "снова", now=20)
        self.assertEqual(keys(b, 21), ["y"])
        self.assertEqual(b.active(21)[0].since, 20)
        self.assertEqual(len(b.history()), 2)

    def test_live_yellow_repost_keeps_since(self):
        b = MessageBoard()
        b.post("y", Level.YELLOW, "а", now=0)
        b.post("y", Level.YELLOW, "б", now=3)
        self.assertEqual(b.active(4)[0].since, 0)
        self.assertEqual(len(b.history()), 1)

    def test_empty_current(self):
        self.assertEqual(MessageBoard().current(0), (None, 0, 0))


class Rules(unittest.TestCase):
    def test_stale_order_after_10_minutes(self):
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        nz.order.created = (datetime.now() - timedelta(minutes=11)).isoformat(timespec="seconds")
        check(b, st)
        self.assertIn("stale:1", keys(b))
        nz.order.created = (datetime.now() - timedelta(minutes=9)).isoformat(timespec="seconds")
        check(b, st)
        self.assertNotIn("stale:1", keys(b))

    def test_stale_not_while_fueling(self):
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)
        st.preset(nz, PresetKind.MONEY, Decimal(500))
        nz.order.created = (datetime.now() - timedelta(minutes=11)).isoformat(timespec="seconds")
        nz.status = NozzleStatus(State.FUELING, nozzle_up=True, volume=Decimal("5"))
        check(b, st)
        self.assertNotIn("stale:1", keys(b))
        nz.status = NozzleStatus(State.IDLE)
        check(b, st)
        self.assertIn("stale:1", keys(b))

    def test_underfill_message_with_refund(self):
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)
        nz.order = Order(PresetKind.VOLUME, Decimal(40), Decimal("70"), payment="наличные")
        nz.status = NozzleStatus(State.FINISHED, nozzle_up=False, volume=Decimal("37.12"),
                                 amount=Decimal("2598.40"), price=Decimal("70"))
        nz.awaiting = True
        check(b, st)
        m = next(m for m in b.active(0) if m.key == "underfill:1")
        self.assertEqual(m.level, Level.RED)
        self.assertEqual(m.text, "ТРК 1: недолив — оформите возврат 201,60 ₽")
        nz.awaiting, nz.order = False, None
        check(b, st)
        self.assertNotIn("underfill:1", keys(b))

    def test_underfill_refund_from_pending_fill(self):
        """АЗТ, режим confirm_first: после «8» колонка в 0 л, итоги налива — в pending_fill."""
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)
        nz.order = Order(PresetKind.MONEY, Decimal(2000), Decimal("70"), payment="наличные")
        nz.status = NozzleStatus(State.IDLE)
        nz.pending_fill = FillResult(Decimal("20"), Decimal("1400.00"), Decimal("70"))
        nz.awaiting = True
        check(b, st)
        m = next(m for m in b.active(0) if m.key == "underfill:1")
        self.assertEqual(m.text, "ТРК 1: недолив — оформите возврат 600,00 ₽")

    def test_link_message_cleared_when_back(self):
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)
        orig = nz.line.driver.poll

        def dead(addr):
            raise ProtocolError("нет ответа")
        nz.line.driver.poll = dead
        st.poll_once()
        check(b, st)
        self.assertIn("link:1", keys(b))
        self.assertEqual(b.active(0)[0].text, "Нет связи с ТРК 1")
        nz.line.driver.poll = orig
        st.poll_once()
        check(b, st)
        self.assertNotIn("link:1", keys(b))

    def test_one_nozzle_offline_message(self):
        st, b = make(), MessageBoard()
        orig = st.find(1, 1).line.driver.poll
        addr = st.find(1, 1).addr

        def half(a):                                            # молчит только пист. 1 ТРК 1
            if a == addr:
                raise ProtocolError("нет ответа")
            return orig(a)
        st.find(1, 1).line.driver.poll = half
        st.poll_once()
        check(b, st)
        texts = [m.text for m in b.active(0) if m.pump == 1]
        self.assertEqual(texts, ["ТРК 1, пист. 1: нет связи"])
        self.assertEqual(b.get("link:1").level, Level.YELLOW)          # часть пистолетов — жёлтое
        st.find(1, 1).line.driver.poll = orig
        st.poll_once()
        check(b, st)
        self.assertNotIn("link:1", keys(b))

    def test_link_back_green_after_long_loss(self):
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)
        orig = nz.line.driver.poll

        def dead(addr):
            raise ProtocolError("нет ответа")
        nz.line.driver.poll = dead
        st.poll_once()
        check_station(b, st, datetime.now(), 0.0, 10)
        self.assertEqual(b.get("link:1").level, Level.RED)             # молчит вся ТРК — красное
        nz.line.driver.poll = orig
        st.poll_once()
        check_station(b, st, datetime.now(), 5.0, 10)
        self.assertEqual([(m.level, m.text) for m in b.active(5.0) if m.pump == 1],
                         [(Level.GREEN, "Связь с ТРК 1 восстановлена")])
        self.assertEqual([m.key for m in b.active(16.0) if m.pump == 1], [])       # зелёное гаснет само

    def test_short_link_blink_no_green(self):
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)
        orig = nz.line.driver.poll

        def dead(addr):
            raise ProtocolError("нет ответа")
        nz.line.driver.poll = dead
        st.poll_once()
        check_station(b, st, datetime.now(), 0.0, 10)
        nz.line.driver.poll = orig
        st.poll_once()
        check_station(b, st, datetime.now(), 1.0, 10)
        self.assertFalse(b.has("link_ok:1"))

    def test_disabled_pump_silent(self):
        st, b = make(), MessageBoard()
        nz = st.find(1, 1)

        def dead(addr):
            raise ProtocolError("нет ответа")
        nz.line.driver.poll = dead
        st.disable(1)
        st.poll_once()
        check(b, st)
        self.assertNotIn("link:1", keys(b))


if __name__ == "__main__":
    unittest.main()
