"""Audio plumbing: one PulseAudio null sink per meeting, recorded with ffmpeg.

Chromium is started with PULSE_SINK=<sink>, so everything the meeting plays
lands in that sink. ffmpeg records the sink's monitor as raw 16 kHz mono s16le,
which is exactly what Whisper wants and is trivial to inspect while recording.
"""

import asyncio
import logging
import os
import time
from pathlib import Path

import numpy as np

from .config import SAMPLE_RATE

log = logging.getLogger(__name__)


async def _run(*cmd: str) -> str:
    p = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await p.communicate()
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {err.decode().strip()}")
    return out.decode().strip()


class MeetingAudio:
    def __init__(self, meeting_id: str, out_path: Path):
        self.sink = f"meet_{meeting_id}"
        self.out_path = out_path
        self._module_id: str | None = None
        self._ffmpeg: asyncio.subprocess.Process | None = None
        self._read_pos = 0

    async def create_sink(self) -> None:
        self._module_id = await _run(
            "pactl", "load-module", "module-null-sink",
            f"sink_name={self.sink}", f"sink_properties=device.description={self.sink}")

    async def start_recording(self) -> float:
        """Start ffmpeg. Returns the wall-clock time of the first recorded sample.

        ffmpeg needs a second or more to start capturing; every other event
        (speakers, chat, screens) is timed against this, so it must be exact."""
        self.out_path.unlink(missing_ok=True)
        self._ffmpeg = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-y",
            # small Pulse fragments (20 ms) + per-packet flush: the file grows in real time,
            # so its size is an accurate clock (otherwise ffmpeg writes ~8 s at a time)
            "-fragment_size", "3840", "-f", "pulse", "-i", f"{self.sink}.monitor",
            "-ac", "1", "-ar", str(SAMPLE_RATE), "-flush_packets", "1", "-f", "s16le",
            str(self.out_path),
            stderr=asyncio.subprocess.DEVNULL)
        for _ in range(200):  # up to 10s
            if self.seconds_recorded() > 0.2:
                break
            if self._ffmpeg.returncode is not None:
                raise RuntimeError("ffmpeg exited immediately; is PulseAudio running?")
            await asyncio.sleep(0.05)
        start = time.time() - self.seconds_recorded()
        log.info("recording %s -> %s", self.sink, self.out_path)
        return start

    def seconds_recorded(self) -> float:
        try:
            return self.out_path.stat().st_size / (2 * SAMPLE_RATE)
        except FileNotFoundError:
            return 0.0

    def new_audio_is_silent(self, threshold: float = 0.003) -> bool:
        """RMS of the audio written since the last call is below threshold."""
        try:
            with open(self.out_path, "rb") as f:
                f.seek(self._read_pos)
                buf = f.read()
        except FileNotFoundError:
            return True
        buf = buf[: len(buf) - len(buf) % 2]
        self._read_pos += len(buf)
        if not buf:
            return True
        x = np.frombuffer(buf, dtype=np.int16).astype(np.float32) / 32768.0
        return float(np.sqrt(np.mean(x * x))) < threshold

    async def stop(self) -> None:
        if self._ffmpeg and self._ffmpeg.returncode is None:
            self._ffmpeg.terminate()
            try:
                await asyncio.wait_for(self._ffmpeg.wait(), 10)
            except asyncio.TimeoutError:
                self._ffmpeg.kill()
        if self._module_id:
            try:
                await _run("pactl", "unload-module", self._module_id)
            except RuntimeError as e:
                log.warning("could not unload sink: %s", e)
            self._module_id = None


async def convert_to_pcm(src: Path, dst: Path) -> float:
    """Convert any audio/video file to raw 16 kHz mono s16le. Returns duration in seconds."""
    await _run("ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
               "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", str(dst))
    return os.path.getsize(dst) / (2 * SAMPLE_RATE)


def load_pcm(path: Path) -> np.ndarray:
    return np.fromfile(path, dtype=np.int16).astype(np.float32) / 32768.0
