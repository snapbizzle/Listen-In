"""All settings come from environment variables (see .env.example)."""

import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


API_KEY = os.environ.get("API_KEY", "")
DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
DB_PATH = DATA_DIR / "notetaker.db"
# The bot's saved Teams sign-in (see app/teams_session.py). Never served over HTTP.
TEAMS_SESSION_PATH = DATA_DIR / "secrets" / "teams-session.json"

# Bot
BOT_NAME = os.environ.get("BOT_NAME", "Notetaker")
LOBBY_TIMEOUT_S = _int("LOBBY_TIMEOUT_S", 15 * 60)       # give up if nobody admits us
MAX_MEETING_S = _int("MAX_MEETING_S", 4 * 60 * 60)        # hard cap on recording length
SILENCE_TIMEOUT_S = _int("SILENCE_TIMEOUT_S", 10 * 60)    # leave after this much silence
HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true"  # keep false: Teams needs real audio output
VIEWPORT = (1920, 1080)  # big window = legible shared screens
CHROMIUM_PATH = os.environ.get("CHROMIUM_PATH") or None  # default: Playwright's bundled Chromium

# Capture
SCREEN_INTERVAL_S = _float("SCREEN_INTERVAL_S", 3)        # how often to look at the shared screen
SCREEN_CHANGE_THRESHOLD = _float("SCREEN_CHANGE_THRESHOLD", 0.01)  # 0..1, fraction of pixels changed
CHAT_INTERVAL_S = _float("CHAT_INTERVAL_S", 5)
ROSTER_INTERVAL_S = _float("ROSTER_INTERVAL_S", 120)
SPEAKER_POLL_MS = _int("SPEAKER_POLL_MS", 250)

# Transcription (faster-whisper)
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")  # tiny|base|small|medium|large-v3|distil-large-v3
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")  # cpu|cuda
WHISPER_COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")
WHISPER_LANGUAGE = os.environ.get("WHISPER_LANGUAGE") or None  # None = auto-detect

# Diarization (pyannote). Needs a Hugging Face token with the model's terms accepted.
HF_TOKEN = os.environ.get("HF_TOKEN", "")
DIARIZATION_MODEL = os.environ.get("DIARIZATION_MODEL", "pyannote/speaker-diarization-community-1")
# Used when HF_TOKEN isn't set: the sherpa-onnx diarizer (no token, no torch). Lower = more
# readily splits voices into separate speakers; higher = more readily merges them.
DIARIZATION_THRESHOLD = _float("DIARIZATION_THRESHOLD", 0.35)
# Teams' speaking indicator trails the audio slightly; shift it back by this much.
SPEAKER_UI_LAG_S = _float("SPEAKER_UI_LAG_S", 0.4)

SAMPLE_RATE = 16000  # whisper's native rate; audio is stored as raw s16le mono at this rate

DATA_DIR.mkdir(parents=True, exist_ok=True)
