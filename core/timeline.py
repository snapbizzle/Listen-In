"""Shared by the Teams bot and the desktop recorder: the event log and shared-screen frame keeper.

No browser or audio dependencies here, so the desktop app can import it too.
"""

import json
import time
from pathlib import Path

from PIL import Image, ImageChops

UNSETTLED_MAX_S = 30  # keep a frame at least this often while the screen never settles


class EventLog:
    """events.jsonl: one {"t": seconds since recording start, "type": ...} object per line."""

    def __init__(self, path: Path, rec_start: float):
        self.path = path
        self.rec_start = rec_start
        self._f = open(path, "a", encoding="utf-8")

    def write(self, type_: str, t: float | None = None, **data) -> None:
        t = time.time() - self.rec_start if t is None else t
        self._f.write(json.dumps({"t": round(t, 2), "type": type_, **data}) + "\n")
        self._f.flush()

    def close(self) -> None:
        self._f.close()


class ScreenKeeper:
    """Decides which screen samples are worth keeping and saves them to screens/.

    A frame is kept when it differs from the last kept frame AND has settled (looks
    the same as the previous sample), so app switches, scrolling and slide transitions
    don't produce a burst of half-drawn frames. A screen that never settles (video,
    live demo) still gets a frame every UNSETTLED_MAX_S."""

    def __init__(self, screens_dir: Path, log: EventLog, threshold: float):
        self.screens_dir = screens_dir
        self.screens_dir.mkdir(parents=True, exist_ok=True)
        self.log = log
        self.threshold = threshold
        self._last_frame: Image.Image | None = None
        self._prev_sample: Image.Image | None = None
        self._unsettled_since: float | None = None
        self._frame_no = 0

    def reset(self) -> None:
        """Forget history, e.g. when a screen share ends."""
        self._last_frame = self._prev_sample = self._unsettled_since = None

    def consider(self, img: Image.Image) -> bool:
        """Feed one sample. Returns True if it was saved."""
        small = self._small(img)
        prev, self._prev_sample = self._prev_sample, small
        now = time.time()
        if self._last_frame is not None and self._diff(small, self._last_frame) < self.threshold:
            self._unsettled_since = None
            return False  # same as what we already kept
        settled = prev is not None and self._diff(small, prev) < self.threshold
        if self._unsettled_since is None:
            self._unsettled_since = now
        if settled or now - self._unsettled_since >= UNSETTLED_MAX_S:
            self._last_frame = small
            self._unsettled_since = None
            self._save(img)
            return True
        return False

    @staticmethod
    def _small(img: Image.Image) -> Image.Image:
        return img.convert("L").resize((192, 108))  # fine enough that one new line of slide text registers

    @staticmethod
    def _diff(a: Image.Image, b: Image.Image) -> float:
        """Fraction of pixels that changed. The per-pixel tolerance ignores compression shimmer."""
        d = ImageChops.difference(a, b).point(lambda p: 255 if p > 32 else 0)
        return d.histogram()[255] / (a.width * a.height)

    def _save(self, img: Image.Image) -> None:
        self._frame_no += 1
        t = time.time() - self.log.rec_start
        hh, mm, ss = int(t // 3600), int(t % 3600 // 60), int(t % 60)
        name = f"{self._frame_no:03d}_{hh:02d}-{mm:02d}-{ss:02d}.jpg"
        img.convert("RGB").save(self.screens_dir / name, "JPEG", quality=85)
        self.log.write("screen", file=f"screens/{name}")
