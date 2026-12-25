"""Navigation targets. Reports remain owned by the tools that produce them."""
from contextlib import closing
import os
from pathlib import Path
import subprocess
import webbrowser

import win32api
import win32gui
import win32process
import win32wnet
import session

from . import lifecycle as life


MENU = (
    ("Session", ("Start Playing", "Session status", "Gameplay display", "Display layout")),
    ("Character", ("Collect Build", "Collect Gear", "Passive tree", "Compare snapshots")),
    ("Mapping", ("Collect Maps", "Run order", "Atlas progression", "First Maps")),
    ("Trading", ("Arbitrage Alert", "Wallet estimate", "Trade history", "Scan settings")),
    ("Analysis", ("Latest review", "Session history", "Earnings", "Upgrade benchmarks")),
    ("Resources", ("Guides", "Recordings", "Transcripts", "Settings")),
)
GUIDES = {
    "First Maps": "first-maps.html", "Passive tree": "first-maps.html#passives",
    "Atlas progression": "first-maps.html#atlas-gold", "Compare snapshots": "before-after.html",
    "Upgrade benchmarks": "gear.html", "Campaign": "campaign.html", "Endgame": "endgame.html",
    "Loot guide": "loot-guide.html", "Pricing": "pricing.html",
    "Performance": "History/performance.html", "Chronicle": "History/chronicle.html",
}
TOOLS = Path(os.environ.get("POM_TOOLS_DIR", "D:/MercantilePrivate"))
COLLECTORS = {"Collect Build": "GearBatch/Collect Build.pyw", "Collect Gear": "GearBatch/Collect Gear.pyw",
              "Collect Maps": "MapBatch/map_batch.pyw"}
CONFIG = Path.home() / ".config/path-of-mercantile"


def guide_root():
    try:
        path = Path((CONFIG / "passive-guide").read_text(encoding="utf-8-sig").strip())
        if path.is_absolute():
            return path
    except (OSError, ValueError):
        pass
    return None


def open_file(path, anchor=""):
    if not path.exists():
        raise FileNotFoundError(f"Unavailable on this desktop\n{path}")
    if anchor:
        if not webbrowser.open(path.as_uri() + "#" + anchor):
            raise OSError("Could not open the guide in your browser.")
    else:
        os.startfile(str(path))


def guide(label, league):
    root = guide_root()
    if not root:
        raise ValueError(f"Guide location unavailable. Check {CONFIG / 'passive-guide'}.")
    relative = f"History/Earnings/{league}/index.html" if label == "Earnings" else GUIDES[label]
    file, _, section = relative.partition("#")
    open_file(root / file, section)


def studio(transcripts=False):
    if win32wnet.WNetGetConnection("K:").rstrip("\\").lower() != r"\\dxp4800plus-bag\python_projects":
        raise OSError("Check the private projects drive mapping.")
    root = Path("K:/obs-landing")
    if not transcripts:
        return root / "Start Here.html"
    return [(f"{p.parent.parent.name}   ·   {p.parent.name[13:]}", p)
            for p in sorted(root.glob("[0-9][0-9][0-9]-*/Transcript - */Transcript.html"), reverse=True)]


def report(label, profile):
    if label == "Wallet estimate":
        import wealth
        return "\n".join(wealth.display_lines(profile, details=True))
    if label == "Trade history":
        import trade_log
        return "\n".join(trade_log.display_lines(profile))
    if label == "Run order":
        source = TOOLS / "MapBatch" / "Restock.md"
        return source.read_text(encoding="utf-8-sig")
    raise KeyError(label)


def batch_summary():
    reader = TOOLS / "MapBatch/read_batch.py"
    if not reader.is_file():
        raise FileNotFoundError(str(reader))
    result = subprocess.run([life.interpreter(), "-B", reader], cwd=reader.parent,
                            creationflags=life.HIDDEN, timeout=8, stdin=subprocess.DEVNULL,
                            env=life.environment({}), capture_output=True, text=True, encoding="utf8")
    return result.stderr if result.returncode else result.stdout


def reviews(profile):
    """Order by gameplay, never by the time an old review was regenerated."""
    import sqlite3
    folder = profile / "live/reviews"
    try:
        with closing(sqlite3.connect((profile / "observations.sqlite3").as_uri() + "?mode=ro",
                                     uri=True, timeout=.1)) as db:
            return [(stamp, folder / (key + ".html")) for key, stamp in db.execute(
                "SELECT id, start FROM gold_sessions WHERE ended IS NOT NULL ORDER BY start DESC")
                if Path(key).name == key and (folder / (key + ".html")).is_file()]
    except sqlite3.Error:
        return []


def collector_window(label):
    windows = []

    def match(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "TkTopLevel"
                and win32gui.GetWindowText(hwnd).split("·")[0].strip() == label):
            windows.append(hwnd)
        return True

    win32gui.EnumWindows(match, None)
    return windows[0] if windows else None


def created(pid):
    try:
        with closing(win32api.OpenProcess(0x101000, False, pid)) as handle:
            if not session.signaled(handle):
                return win32process.GetProcessTimes(handle)["CreationTime"].timestamp()
    except win32api.error:
        pass
    return None


class Collectors:
    """Retain only launch receipts. The collectors handle their own save/close."""
    def __init__(self, folder):
        self.path = folder / "collectors.json"
        self.children = {}

    def active(self):
        self.children = {key: child for key, child in self.children.items() if child.poll() is None}
        result = set(self.children)
        for label, receipt in life.load(self.path).items():
            if (label in COLLECTORS and isinstance(receipt, list) and len(receipt) == 2
                    and type(receipt[0]) is int and receipt[1] and created(receipt[0]) == receipt[1]):
                result.add(label)
        return sorted(result)

    def open(self, label):
        hwnd = collector_window(label)
        if hwnd:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, 9)
            win32gui.SetForegroundWindow(hwnd)
            return
        if label in self.active():
            return
        script = TOOLS / COLLECTORS[label]
        if not script.is_file():
            raise FileNotFoundError(str(script))
        child = subprocess.Popen([life.interpreter(True), "-B", script], cwd=script.parent,
                                 creationflags=life.HIDDEN)
        self.children[label] = child
        receipts = life.load(self.path)
        receipts[label] = [child.pid, created(child.pid)]
        life.save(self.path, receipts)
