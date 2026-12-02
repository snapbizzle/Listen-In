"""Local capture: your microphone and the meeting audio as two tracks, plus screen samples.

Both tracks are 16 kHz mono s16le, positioned by wall-clock time so they stay aligned
with each other and with the screen timeline even if a device hiccups or goes quiet.
"""

import logging
import sys
import threading
import time
from pathlib import Path

import numpy as np

from core.timeline import EventLog, ScreenKeeper

log = logging.getLogger(__name__)

SR = 16000
BLOCK_S = 0.1


def list_devices() -> tuple[list[str], list[str]]:
    """(microphones, speakers) by name, for the settings dropdowns."""
    import soundcard as sc
    return [m.name for m in sc.all_microphones()], [s.name for s in sc.all_speakers()]


def _pick(devices, name, default):
    for d in devices:
        if name and d.name == name:
            return d
    return default


class Track:
    """Records one device in a thread into a raw PCM file; exposes a live level for the UI."""

    def __init__(self, label: str, path: Path, open_device, t0: float):
        self.label = label
        self.path = path
        self._open_device = open_device  # callable returning a soundcard microphone object
        self.t0 = t0
        self.level = 0.0  # 0..1, for the meter
        self.error: str | None = None
        self._written = 0
        self._latency_logged = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"rec-{label}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)

    def _run(self) -> None:
        try:
            dev = self._open_device()
            with open(self.path, "wb") as f, dev.recorder(samplerate=SR, blocksize=int(SR * BLOCK_S)) as rec:
                while not self._stop.is_set():
                    data = rec.record(numframes=int(SR * BLOCK_S))
                    mono = data.mean(axis=1) if data.ndim == 2 else data
                    self._place(f, mono.astype(np.float32), self._latency(rec))
        except Exception as e:  # a missing/unplugged device shouldn't kill the other track
            log.exception("%s track failed", self.label)
            self.error = f"{type(e).__name__}: {e}"
            self.level = 0.0

    def _latency(self, rec) -> float:
        """Seconds the audio spent in buffers before reaching us, when the backend reports it
        (PulseAudio does; Windows' shared-mode buffering is typically only 10-30 ms). Without
        it, two devices with different buffering would be shifted against each other."""
        try:
            lat = float(getattr(rec, "latency", 0.0) or 0.0)
        except Exception:
            lat = 0.0
        lat = min(max(lat, 0.0), 2.0)
        if not self._latency_logged:
            self._latency_logged = True
            log.info("%s track: buffering latency %.0f ms", self.label, lat * 1000)
        return lat

    def _place(self, f, block: np.ndarray, latency: float = 0.0) -> None:
        """Write the block where it belongs in time: pad gaps with silence, drop overlaps."""
        end_expected = int((time.time() - latency - self.t0) * SR)
        start_expected = end_expected - len(block)
        if start_expected - self._written > SR // 4:  # >250 ms missing: device stalled; fill
            gap = start_expected - self._written
            f.write(np.zeros(gap, dtype=np.int16).tobytes())
            self._written += gap
        elif self._written - start_expected > SR // 4:  # device clock running fast: trim
            block = block[self._written - start_expected:]
        pcm = (np.clip(block, -1, 1) * 32767).astype(np.int16)
        f.write(pcm.tobytes())
        f.flush()
        self._written += len(pcm)
        rms = float(np.sqrt(np.mean(block * block))) if len(block) else 0.0
        self.level = min(1.0, (20 * np.log10(rms + 1e-6) + 60) / 60)  # -60..0 dBFS -> 0..1


class ScreenSampler:
    """Grabs the Teams window (or the whole screen) every few seconds and keeps settled frames."""

    def __init__(self, mode: str, keeper: ScreenKeeper, interval_s: float):
        self.mode = mode  # "teams" | "screen" | "off"
        self.keeper = keeper
        self.interval_s = interval_s
        self.status = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="screens", daemon=True)

    def start(self) -> None:
        if self.mode != "off":
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def _run(self) -> None:
        import mss
        from PIL import Image
        with mss.MSS() as sct:
            while not self._stop.wait(self.interval_s):
                try:
                    if self.mode == "teams":
                        rect = find_teams_window()
                        if rect is None:
                            self.status = "Teams window not visible: not capturing"
                            continue
                        left, top, right, bottom = rect
                        region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
                    else:
                        region = sct.monitors[1]  # primary monitor
                    shot = sct.grab(region)
                    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                    self.status = "capturing"
                    self.keeper.consider(img)
                except Exception as e:
                    self.status = f"screen capture error: {e}"
                    log.exception("screen sample failed")


def find_teams_window() -> tuple[int, int, int, int] | None:
    """Screen rectangle of the largest visible, non-minimized Teams window (Windows only)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found: list[tuple[int, tuple[int, int, int, int]]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if "Microsoft Teams" not in buf.value:
            return True
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        w, h = r.right - r.left, r.bottom - r.top
        if w > 200 and h > 150:
            found.append((w * h, (r.left, r.top, r.right, r.bottom)))
        return True

    user32.EnumWindows(each, 0)
    return max(found)[1] if found else None


class Recorder:
    """One recording session: mic.pcm, meeting.pcm, events.jsonl, screens/."""

    def __init__(self, out_dir: Path, mic_name: str = "", speaker_name: str = "",
                 screen_mode: str = "teams", screen_interval_s: float = 3.0, screen_threshold: float = 0.01):
        import soundcard as sc
        self.out_dir = out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = time.time()

        def open_mic():
            return _pick(sc.all_microphones(), mic_name, sc.default_microphone())

        def open_loopback():
            spk = _pick(sc.all_speakers(), speaker_name, sc.default_speaker())
            return sc.get_microphone(id=str(spk.name), include_loopback=True)

        self.mic = Track("mic", out_dir / "mic.pcm", open_mic, self.t0)
        self.meeting = Track("meeting", out_dir / "meeting.pcm", open_loopback, self.t0)
        self.log = EventLog(out_dir / "events.jsonl", self.t0)
        self.screens = ScreenSampler(screen_mode, ScreenKeeper(out_dir / "screens", self.log, screen_threshold),
                                     screen_interval_s)

    def start(self) -> None:
        self.mic.start()
        self.meeting.start()
        self.screens.start()

    def stop(self) -> float:
        """Stop everything; returns the duration in seconds."""
        self.screens.stop()
        self.mic.stop()
        self.meeting.stop()
        self.log.close()
        return time.time() - self.t0
