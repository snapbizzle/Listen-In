"""Raw track I/O: 16 kHz mono signed 16-bit PCM, the format the recorder writes."""

from pathlib import Path

import numpy as np


def load_pcm(path: Path) -> np.ndarray:
    """Read a raw s16le track as float32 in [-1, 1]."""
    return np.fromfile(path, dtype=np.int16).astype(np.float32) / 32768.0
