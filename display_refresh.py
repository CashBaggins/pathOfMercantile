"""Bounded, read-only display jobs. No Tk objects or financial actions on workers."""
from datetime import datetime
from time import time

import wealth
from desk_poll import Reader
from wallet_feedback import latest_partial
from observation_snapshot import display_replay


def _revision(folder):
    def stamp(path):
        try:
            stat = path.stat()
            return stat.st_mtime_ns, stat.st_size
        except FileNotFoundError:
            return None

    return stamp(folder / "my_currency.json"), stamp(wealth.ledger(folder))


def _wallet(reader, folder, saved, started):
    before = _revision(folder)
    at = time()
    with display_replay():
        view = wealth.saved_report(folder) if saved else wealth.report(folder)
    if before != _revision(folder):
        return None  # wallet or ledger changed during this read
    view.mark["DisplayAt"] = at
    start = view.mark.get("SessionStart")
    view.mark["CurrencyPartial"] = latest_partial(view.receipts, started if start is None else start, at)
    if view.reference_stamp:
        view.mark["DisplayFeedAt"] = datetime.fromisoformat(view.reference_stamp).timestamp()
    return before, view


class WalletRefresh:
    """The saved mark can advance even while a previous projection is replaying."""

    def __init__(self, folder):
        self.folder = folder
        self.started = time()
        self.saved = Reader("Saved balances", _wallet, dated=True)
        self.full = Reader("Wallet history", _wallet, dated=True)
        self.again = self.replay = False
        self.revision = self.report = None
        self.failed = False

    def request(self, *, changed=False):
        if changed:
            self.failed = self.report is not None  # retain and date the previous mark during refresh
            self.saved.invalidate()
            self.full.invalidate()
        self.again = True

    def poll(self):
        saved = self.saved.take()
        if saved:
            if saved.value:
                revision, view = saved.value
                if (revision != self.revision or not self.report or view.wallet != self.report.wallet
                        or view.reference_stamp != self.report.reference_stamp
                        or view.market != self.report.market
                        or view.mark.get("SessionID") != self.report.mark.get("SessionID")):
                    self.full.invalidate()
                    self.revision, self.report = revision, view
                    self.failed = False
                self.replay = True
            else:
                self.failed = True  # keep the dated mark until the next event
        full = self.full.take()
        if full:
            if full.value and full.value[0] == self.revision:
                view = full.value[1]
                if view.mark["DisplayAt"] >= self.report.mark["DisplayAt"]:
                    self.report = view
                    self.failed = False
            else:
                self.failed = True
        if self.again and self.saved.request(self.folder, True, self.started):
            self.again = False
        if self.replay and self.saved.started is None and self.full.request(self.folder, False, self.started):
            self.replay = False
        return self.report

    @property
    def busy(self):
        return self.saved.started is not None or self.full.started is not None

    def close(self):
        self.saved.close()
        self.full.close()
