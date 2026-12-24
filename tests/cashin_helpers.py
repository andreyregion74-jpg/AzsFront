"""Стенд для тестов службы купюроприёмника: эмулятор, журнал, подставные часы, шаги без потока."""

from azsfront.cashin.ccnet import CcnetAcceptor
from azsfront.cashin.emul import CcnetEmulator
from azsfront.cashin.journal import CashInJournal
from azsfront.cashin.service import CashInService
from azsfront.controller import Journal
from azsfront.transport import LoopTransport


class Rig:
    def __init__(self, cfg=None):
        self.t = 1000.0
        self.db = Journal(":memory:")
        self.emu = CcnetEmulator(clock=lambda: self.t)
        self.cfg = cfg or {}
        self.events = []
        self.boot()

    def __del__(self):
        self.db.db.close()

    def boot(self, handler=None):
        """Запуск программы: новая служба на той же базе и том же приёмнике."""
        self.journal = CashInJournal(self.db)
        self.line = LoopTransport(handler or self.emu.handle)
        self.svc = CashInService(CcnetAcceptor(self.line), self.journal, self.cfg, clock=lambda: self.t)
        self.svc.on_event = lambda kind, data: self.events.append((kind, data))
        self.svc.begin()

    def run(self, seconds=2.0, until=None):
        end = self.t + seconds
        while self.t < end:
            if until and until():
                return True
            self.svc.step()
            self.t += 0.2
        return bool(until and until())

    def ready(self):
        assert self.run(20, lambda: self.svc.ready), self.svc.status()
        return self

    def names(self, *kinds):
        return [e for e in self.events if e[0] in kinds]

    def states(self):
        return [(int(b["amount"]), b["state"]) for b in self.journal.bills()]
