"""Turns a recording (mic.pcm + meeting.pcm + events.jsonl + screens/) into
transcript.md / transcript.json / screens and a zip for Claude.

Two tracks:
  meeting.pcm - the digital audio Windows sends to your speakers/headset (before the
                speakers, so their quality and room noise don't matter)
  mic.pcm     - your microphone. On laptop speakers it also hears the meeting (echo).

Echo handling: we learn how much of the meeting leaks into the mic, then keep the mic
only where it is clearly louder than that leak (you're talking). Everything else on the
mic (echo, background noise) is left out, so the others' voices come only from the clean
digital track. The same "you're talking" mask decides which words are yours.
"""

import json
import logging
from pathlib import Path

import numpy as np

from core import assemble, config, diarize
from core.audio import load_pcm
from core.transcribe import transcribe

log = logging.getLogger(__name__)

SR = config.SAMPLE_RATE
FRAME = SR // 50          # 20 ms analysis frames
ECHO_BACK, ECHO_AHEAD = 15, 2  # after alignment, echo (with room reverb) trails the meeting by up to ~300 ms
TARGET_RMS = 0.08         # speech level both tracks are brought to before mixing (about -22 dBFS)
NOISE_CAP = 0.004         # laptop mic background noise stays below this (about -48 dBFS)


def frame_rms(x: np.ndarray) -> np.ndarray:
    n = len(x) // FRAME
    if n == 0:
        return np.zeros(0, np.float32)
    f = x[: n * FRAME].reshape(n, FRAME)
    return np.sqrt(np.mean(f * f, axis=1))


def _sliding_max(x: np.ndarray, back: int, ahead: int) -> np.ndarray:
    """Max over the window [i - back, i + ahead] for each frame i."""
    out = x.copy()
    for k in range(1, back + 1):
        out[k:] = np.maximum(out[k:], x[:-k])
    for k in range(1, ahead + 1):
        out[:-k] = np.maximum(out[:-k], x[k:])
    return out


def echo_lag(mic: np.ndarray, meeting: np.ndarray, max_lag_s: float = 2.0) -> tuple[int, float]:
    """How many samples the mic track is behind the meeting track, measured from the echo.

    The two devices are captured with different delays (often a few hundred ms), and the
    echo gate needs them lined up. Uses GCC-PHAT (cross-correlation of the waveforms,
    normalized so only timing counts) over stretches where the meeting is playing: an echo
    is a filtered copy of the meeting audio and gives one sharp peak at its delay.
    Returns (lag in samples, peak strength); without a clear peak (no echo, e.g. a headset)
    the lag is 0."""
    max_lag = int(max_lag_s * SR)
    win = 8 * SR
    n = min(len(mic), len(meeting))
    playing = frame_rms(meeting[:n]) > 0.005
    starts = [s for s in range(0, n - win + 1, win)
              if playing[s // FRAME:(s + win) // FRAME].mean() > 0.6]
    if not starts:
        return 0, 0.0
    starts = starts[:: max(1, len(starts) // 12)][:12]  # up to 12 stretches across the meeting
    nfft = 1 << int(np.ceil(np.log2(2 * win)))
    acc = np.zeros(2 * max_lag + 1)
    for s in starts:
        x = np.fft.rfft(meeting[s:s + win], nfft)
        y = np.fft.rfft(mic[s:s + win], nfft)
        cross = y * np.conj(x)
        cc = np.fft.irfft(cross / (np.abs(cross) + 1e-12), nfft)
        acc += np.concatenate([cc[-max_lag:], cc[:max_lag + 1]])  # lags -max..+max
    peak = int(np.argmax(acc))
    strength = float((acc[peak] - acc.mean()) / (acc.std() + 1e-12))
    if strength < 10:
        return 0, strength
    return peak - max_lag, strength


def align(mic: np.ndarray, lag: int) -> np.ndarray:
    """Shift the mic track by -lag samples (positive lag = mic behind)."""
    if lag > 0:
        return np.concatenate([mic[lag:], np.zeros(lag, mic.dtype)])
    if lag < 0:
        return np.concatenate([np.zeros(-lag, mic.dtype), mic[:lag]])
    return mic


def _dilate(mask: np.ndarray, before: int, after: int) -> np.ndarray:
    out = mask.copy()
    for k in range(1, after + 1):     # stay open a little after you stop (word endings)
        out[k:] |= mask[:-k]
    for k in range(1, before + 1):    # open a little before (word onsets)
        out[:-k] |= mask[k:]
    return out


def you_mask(mic: np.ndarray, meeting: np.ndarray) -> tuple[np.ndarray, float]:
    """Per-frame bool: you're talking (mic clearly above the expected echo and noise).
    Expects the tracks already lined up (see echo_lag/align).

    Returns (mask, echo coupling). Coupling ~0 with a headset; larger on laptop speakers."""
    m, r = frame_rms(mic), frame_rms(meeting)
    n = min(len(m), len(r))
    m, r = m[:n], r[:n]
    if n == 0:
        return np.zeros(0, bool), 0.0
    ref = _sliding_max(r, ECHO_BACK, ECHO_AHEAD)
    # Mic background noise, from its quietest moments. Capped: when the call never pauses,
    # the "quietest" mic frames are still echo, which must not count as noise.
    noise = min(max(float(np.percentile(m, 5)), 1e-4), NOISE_CAP)
    active = ref > 0.01
    # How much of the meeting leaks into the mic: a high percentile of mic/meeting while the
    # meeting plays (most of that time you're listening, so it's echo; the top 10% allows
    # for you talking over someone).
    coupling = float(np.percentile(m[active] / ref[active], 90)) if active.sum() > 50 else 0.0
    talking = (m > np.maximum(2.0 * coupling * ref, 3.0 * noise)) & (m > 0.003)
    return _dilate(talking, before=3, after=15), coupling


def _speech_level(x: np.ndarray, frames: np.ndarray) -> float:
    rms = frame_rms(x)[: len(frames)]
    sel = rms[frames[: len(rms)]]
    return float(np.median(sel)) if len(sel) > 10 else 0.0


def _gain(level: float) -> float:
    return min(10.0, TARGET_RMS / level) if level > 1e-4 else 1.0


def clean_mix(mic: np.ndarray, meeting: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Meeting audio + your gated mic, both at a similar speech level."""
    n = len(mic)
    # frame mask -> per-sample gain with ~10 ms fades, so the gate doesn't click
    g = np.repeat(mask.astype(np.float32), FRAME)
    g = np.pad(g, (0, max(0, n - len(g))))[:n]
    ramp = np.ones(SR // 100, np.float32) / (SR // 100)
    g = np.convolve(g, ramp, mode="same")
    meet_frames = frame_rms(meeting) > 0.005
    mic_gain = _gain(_speech_level(mic, mask))
    meet_gain = _gain(_speech_level(meeting, meet_frames))
    mix = meeting * meet_gain + mic * g * mic_gain
    peak = float(np.max(np.abs(mix))) if n else 0.0
    return mix / peak * 0.95 if peak > 0.95 else mix


def label_words(words: list[dict], mask: np.ndarray, me: str, voice: list[diarize.Turn]) -> list[dict]:
    """Your words: mostly inside the you-are-talking mask. Others: by voice cluster."""
    names: dict[str, str] = {}
    for w in words:
        a, b = int(w["start"] * 50), max(int(w["end"] * 50), int(w["start"] * 50) + 1)
        if len(mask[a:b]) and float(np.mean(mask[a:b])) > 0.5:
            w["speaker"] = me
            continue
        cluster = diarize.label_at(voice, w["start"], w["end"]) if voice else "others"
        if cluster is None:
            w["speaker"] = None
        else:  # number clusters in order of first appearance
            names.setdefault(cluster, f"Speaker {len(names) + 1}" if voice else "Others")
            w["speaker"] = names[cluster]
    diarize.smooth(words)
    return words


def _has_notes(out_dir: Path) -> bool:
    p = out_dir / "notes.md"
    return p.exists() and p.read_text(encoding="utf-8").strip() != ""


def process(out_dir: Path, meta: dict, me: str, on_status=lambda s: None) -> Path:
    """Transcribe and label the recording, then write the transcript bundle. Returns the zip path.

    The labeled words are kept in words.json, so finalize() can rebuild the transcript later
    (e.g. with notes typed after the meeting) without transcribing again."""
    mic = load_pcm(out_dir / "mic.pcm") if (out_dir / "mic.pcm").exists() else np.zeros(0, np.float32)
    meeting = load_pcm(out_dir / "meeting.pcm") if (out_dir / "meeting.pcm").exists() else np.zeros(0, np.float32)
    n = max(len(mic), len(meeting))
    mic, meeting = np.pad(mic, (0, n - len(mic))), np.pad(meeting, (0, n - len(meeting)))
    meta["duration_s"] = n / SR
    words, language, method = [], "", "none (no speech recorded)"

    if n < SR * 2:
        if not _has_notes(out_dir):
            raise RuntimeError("the recording is empty (no audio from either device)")
    else:
        lag, strength = echo_lag(mic, meeting)
        mic = align(mic, lag)
        mask, coupling = you_mask(mic, meeting)
        log.info("%s: mic/meeting offset %+d ms (echo correlation %.2f), echo coupling %.3f (%s), "
                 "you talking %.0f%% of the time", out_dir.name, 1000 * lag // SR, strength, coupling,
                 "laptop speakers?" if coupling > 0.05 else "headset or quiet speakers", 100 * float(mask.mean()))

        on_status("Transcribing…")
        words, language = transcribe(clean_mix(mic, meeting, mask))
        if not words and not _has_notes(out_dir):
            raise RuntimeError("no speech was detected in the recording")

        if words:
            on_status("Telling voices apart…")
            try:
                voice = diarize.voice_turns(meeting) if float(np.sqrt(np.mean(meeting ** 2))) > 0.001 else []
            except Exception:
                log.exception("voice clustering failed; continuing without it")
                voice = []
            words = label_words(words, mask, me, voice)
            method = (f"`{me}` = speech on this computer's microphone; other voices grouped by voice "
                      f"clustering as Speaker 1, 2, … (names unknown)" if voice else
                      f"`{me}` = speech on this computer's microphone; everyone else = Others")

    (out_dir / "words.json").write_text(json.dumps(
        {"words": words, "language": language, "method": method, "meta": meta}), encoding="utf-8")
    on_status("Writing transcript…")
    return finalize(out_dir)


def finalize(out_dir: Path) -> Path:
    """(Re)build transcript.md/.json and the zip from words.json, screens and the latest notes."""
    saved = json.loads((out_dir / "words.json").read_text(encoding="utf-8"))
    notes = (out_dir / "notes.md").read_text(encoding="utf-8") if (out_dir / "notes.md").exists() else ""
    assemble.build(out_dir, saved["meta"], saved["words"], assemble.load_events(out_dir),
                   saved["method"], saved["language"], notes=notes)
    zip_path = out_dir / f"{out_dir.name}.zip"
    zip_path.write_bytes(assemble.bundle(out_dir, out_dir.name))
    return zip_path
