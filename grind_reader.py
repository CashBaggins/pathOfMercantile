"""Optional foreground signals for the wallet watcher's guarded 1440p capture."""
import cv2
import numpy as np

# Coordinates in 384 x 216 reference space. Both rectangles scale exactly.
TITLE = (168, 0, 48, 12)
FIELD = (156, 48, 72, 60)


def native(box):
    return tuple(v * 20 // 3 for v in box)


def read(capture, box):
    x, y, w, h = native(box)
    patch = capture(x, y, w, h)
    if patch is None:
        return None
    pixels = np.frombuffer(patch.bgra, np.uint8).reshape(h, w, 4)
    return cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGRA2GRAY), box[2:],
                      interpolation=cv2.INTER_AREA)


def tree_header(title):
    # Common central illuminated plaque on the passive and Atlas trees.
    rows = title.mean(axis=1)
    return (rows[3:9].mean() > 204 and 55 < rows[10] < 105
            and rows[:2].mean() < 100 and rows[11] < 100)


def pause_menu(field):
    # Horizontal rules between the English pause menu's stacked buttons.
    rows = field[:, 10:-10].mean(axis=1)
    rules = np.array([10, 14, 22, 28, 32, 40, 46, 50, 56])
    return (rows[rules] < 56).sum() >= 8 and (rows[rules - 1] - rows[rules] > 15).sum() >= 7


class PlayProbe:
    """Keep one reduced motion sample in RAM. Store only categorical changes."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.key = self.previous = self.quiet_since = self.signal = None
        self.due = 0

    def sample(self, now, title, field):
        if title is None or field is None:
            self.previous = self.quiet_since = None
            return "unavailable"
        if tree_header(title):
            self.previous = self.quiet_since = None
            return "tree"
        if pause_menu(field):
            self.previous = self.quiet_since = None
            return "paused"
        last, self.previous = self.previous, field
        if last is None or (cv2.absdiff(field, last) > 18).mean() >= .10:
            self.quiet_since = None
        elif self.quiet_since is None:
            self.quiet_since = now
        if self.quiet_since is not None and now - self.quiet_since >= 16:
            return "still"
        return "normal"

    def poll(self, key, now, capture):
        if key is None or self.key != key or now > self.due + 3:
            self.reset()
            self.key = key
        if key is not None and now >= self.due:
            self.due = now + 2
            self.signal = self.sample(now, read(capture, TITLE), read(capture, FIELD))
        return self.signal
