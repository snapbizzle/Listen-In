"""Settings. The desktop app sets DATA_DIR; the rest can be overridden with environment variables."""

import os
from pathlib import Path

VERSION = "2.0.0"


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()

# Screen capture: keep a frame when at least this fraction of it changed (0..1)
SCREEN_CHANGE_THRESHOLD = _float("SCREEN_CHANGE_THRESHOLD", 0.01)

# Transcription (faster-whisper)
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")  # tiny|base|small|medium|large-v3
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")  # cpu|cuda
WHISPER_COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")
WHISPER_LANGUAGE = os.environ.get("WHISPER_LANGUAGE") or None  # None = auto-detect

# Voice clustering (sherpa-onnx). Lower = more readily splits voices into separate
# speakers; higher = more readily merges them.
DIARIZATION_THRESHOLD = _float("DIARIZATION_THRESHOLD", 0.35)

SAMPLE_RATE = 16000  # Whisper's native rate; tracks are stored as raw s16le mono at this rate

DATA_DIR.mkdir(parents=True, exist_ok=True)
