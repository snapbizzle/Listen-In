"""Turns a local recording (mic.pcm + meeting.pcm + events.jsonl + screens/) into the
same transcript.md / transcript.json / screens bundle the Teams bot produces.

Who said what:
  - Whisper transcribes the two tracks mixed together (one clean timeline, no duplicates).
  - Each word is "you" if it was louder on your microphone than in the meeting audio.
    Teams never plays your own voice back to you, so this holds even on laptop
    speakers, where the mic also picks up the meeting.
  - Other words get a voice cluster from the meeting track alone (Speaker 1, 2, ...).
"""

import logging
from pathlib import Path

import numpy as np

from app import assemble, config, diarize
from app.audio import load_pcm
from app.transcribe import transcribe

log = logging.getLogger(__name__)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x * x))) if len(x) else 0.0


def label_words(words: list[dict], mic: np.ndarray, meeting: np.ndarray, me: str,
                voice: list[diarize.Turn]) -> list[dict]:
    sr = config.SAMPLE_RATE
    names: dict[str, str] = {}
    for w in words:
        s, e = int(w["start"] * sr), int(w["end"] * sr) + 1
        if _rms(mic[s:e]) > _rms(meeting[s:e]) and _rms(mic[s:e]) > 0.003:
            w["speaker"] = me
            continue
        cluster = diarize._label_at(voice, w["start"], w["end"]) if voice else "others"
        if cluster is None:
            w["speaker"] = None
        else:  # number clusters in order of first appearance
            names.setdefault(cluster, f"Speaker {len(names) + 1}" if voice else "Others")
            w["speaker"] = names[cluster]
    diarize._smooth(words)
    return words


def process(out_dir: Path, meta: dict, me: str, on_status=lambda s: None) -> Path:
    """Returns the path of the bundle zip."""
    mic = load_pcm(out_dir / "mic.pcm") if (out_dir / "mic.pcm").exists() else np.zeros(0, np.float32)
    meeting = load_pcm(out_dir / "meeting.pcm") if (out_dir / "meeting.pcm").exists() else np.zeros(0, np.float32)
    n = max(len(mic), len(meeting))
    mic, meeting = np.pad(mic, (0, n - len(mic))), np.pad(meeting, (0, n - len(meeting)))
    if n < config.SAMPLE_RATE * 2:
        raise RuntimeError("the recording is empty (no audio from either device)")
    meta["duration_s"] = n / config.SAMPLE_RATE

    mix = mic + meeting
    peak = float(np.max(np.abs(mix))) or 1.0
    mix = mix / max(peak, 1.0)

    on_status("Transcribing…")
    words, language = transcribe(mix)
    if not words:
        raise RuntimeError("no speech was detected in the recording")

    on_status("Telling voices apart…")
    try:
        voice = diarize.voice_turns(meeting) if _rms(meeting) > 0.001 else []
    except Exception:
        log.exception("voice clustering failed; continuing without it")
        voice = []
    words = label_words(words, mic, meeting, me, voice)
    method = (f"`{me}` = speech on this computer's microphone; other voices grouped by voice "
              f"clustering as Speaker 1, 2, … (names unknown)" if voice else
              f"`{me}` = speech on this computer's microphone; everyone else = Others")

    on_status("Writing transcript…")
    events = assemble.load_events(out_dir)
    assemble.build(out_dir, meta, words, events, method, language)
    zip_path = out_dir / f"{out_dir.name}.zip"
    zip_path.write_bytes(assemble.bundle(out_dir, out_dir.name))
    return zip_path
