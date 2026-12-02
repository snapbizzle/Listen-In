"""Local transcription with faster-whisper. The model loads once and is reused."""

import logging
import threading

import numpy as np

from . import config

log = logging.getLogger(__name__)

_model = None
_lock = threading.Lock()  # one transcription at a time: a small VPS can't run two


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        log.info("loading whisper model %s on %s", config.WHISPER_MODEL, config.WHISPER_DEVICE)
        _model = WhisperModel(config.WHISPER_MODEL, device=config.WHISPER_DEVICE,
                              compute_type=config.WHISPER_COMPUTE,
                              download_root=str(config.DATA_DIR / "models"))
    return _model


def transcribe(audio: np.ndarray) -> tuple[list[dict], str]:
    """Blocking. Returns (words, language); words are {start, end, word}."""
    with _lock:
        if audio.size == 0:
            return [], ""
        segments, info = _get_model().transcribe(
            audio,
            language=config.WHISPER_LANGUAGE,
            vad_filter=True,          # skip silence; big speed-up on meetings
            word_timestamps=True,     # needed to split sentences between speakers
            beam_size=5,
        )
        log.info("transcribing %.0fs of audio (language=%s)", info.duration, info.language)
        words = [{"start": round(w.start, 2), "end": round(w.end, 2), "word": w.word}
                 for s in segments for w in (s.words or [])]
        return words, info.language
