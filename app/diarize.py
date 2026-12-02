"""Who spoke when.

Two sources, fused:
  1. Teams UI: speaker on/off events from the meeting page (real names).
  2. Voice clusters from the audio (pyannote with an HF token, else sherpa-onnx).

Each voice cluster is mapped to the Teams name it overlaps most. Words are then
labeled by the cluster under them, so a name follows the *voice*, which stays
right even when the Teams indicator flickers or lags. Without pyannote, words
are labeled straight from the Teams timeline. Without either, no labels.
"""

import logging
import threading
from collections import defaultdict

import numpy as np

from . import config

log = logging.getLogger(__name__)

Turn = tuple[float, float, str]  # (start, end, label)

_pipeline = None
_lock = threading.Lock()


def pyannote_available() -> bool:
    if not config.HF_TOKEN:
        return False
    try:
        import pyannote.audio  # noqa: F401
        return True
    except ImportError:
        return False


def sherpa_available() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
        return True
    except ImportError:
        return False


def voice_turns(audio: np.ndarray) -> list[Turn]:
    """Blocking. Voice clusters -> turns. [] if no diarizer is available.

    pyannote (needs HF_TOKEN + torch) when configured, else sherpa-onnx (small, no token)."""
    if pyannote_available():
        return _pyannote_turns(audio)
    if sherpa_available():
        return _sherpa_turns(audio)
    return []


# --- sherpa-onnx: pyannote's segmentation model + a WeSpeaker embedding, all ONNX ---------
_SHERPA_URLS = {
    "segmentation.tar.bz2": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                            "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "embedding.onnx": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                      "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
}
_sherpa = None


def _sherpa_models() -> tuple[str, str]:
    """Download the two small models (~33 MB) on first use. Returns (segmentation, embedding) paths."""
    import tarfile
    import urllib.request
    d = config.DATA_DIR / "models" / "sherpa"
    d.mkdir(parents=True, exist_ok=True)
    seg = d / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
    emb = d / "embedding.onnx"
    if not seg.exists():
        log.info("downloading speaker segmentation model")
        tmp = d / "segmentation.tar.bz2"
        urllib.request.urlretrieve(_SHERPA_URLS["segmentation.tar.bz2"], tmp)
        with tarfile.open(tmp) as t:
            t.extractall(d, filter="data")
        tmp.unlink()
    if not emb.exists():
        log.info("downloading speaker embedding model")
        urllib.request.urlretrieve(_SHERPA_URLS["embedding.onnx"], str(emb) + ".part")
        (d / "embedding.onnx.part").rename(emb)
    return str(seg), str(emb)


def _sherpa_turns(audio: np.ndarray) -> list[Turn]:
    global _sherpa
    with _lock:
        import sherpa_onnx as so
        if _sherpa is None:
            seg, emb = _sherpa_models()
            threads = max(1, min(4, (__import__("os").cpu_count() or 2) - 1))
            cfg = so.OfflineSpeakerDiarizationConfig(
                segmentation=so.OfflineSpeakerSegmentationModelConfig(
                    pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=seg), num_threads=threads),
                embedding=so.SpeakerEmbeddingExtractorConfig(model=emb, num_threads=threads),
                clustering=so.FastClusteringConfig(num_clusters=-1, threshold=config.DIARIZATION_THRESHOLD),
            )
            if not cfg.validate():
                raise RuntimeError("invalid sherpa-onnx diarization config")
            _sherpa = so.OfflineSpeakerDiarization(cfg)
        result = _sherpa.process(audio.astype(np.float32)).sort_by_start_time()
        return [(seg.start, seg.end, f"S{seg.speaker:02d}") for seg in result]


def _pyannote_turns(audio: np.ndarray) -> list[Turn]:
    global _pipeline
    with _lock:
        import torch
        from pyannote.audio import Pipeline
        if _pipeline is None:
            log.info("loading diarization model %s", config.DIARIZATION_MODEL)
            _pipeline = Pipeline.from_pretrained(config.DIARIZATION_MODEL, token=config.HF_TOKEN)
            _pipeline.to(torch.device("cuda" if config.WHISPER_DEVICE == "cuda" else "cpu"))
        wav = torch.from_numpy(audio).unsqueeze(0)
        out = _pipeline({"waveform": wav, "sample_rate": config.SAMPLE_RATE})
        ann = getattr(out, "exclusive_speaker_diarization", None) or getattr(out, "speaker_diarization", out)
        return [(t.start, t.end, spk) for t, _, spk in ann.itertracks(yield_label=True)]


def ui_turns(events: list[dict], end_t: float) -> list[Turn]:
    """Teams speaker on/off events -> turns (may overlap when people talk over each other)."""
    open_: dict[str, float] = {}
    turns: list[Turn] = []
    lag = config.SPEAKER_UI_LAG_S
    for e in sorted((e for e in events if e["type"] == "speaker"), key=lambda e: e["t"]):
        t = max(0.0, e["t"] - lag)
        if e["on"]:
            open_.setdefault(e["name"], t)
        elif e["name"] in open_:
            turns.append((open_.pop(e["name"]), t, e["name"]))
    turns += [(s, end_t, n) for n, s in open_.items()]
    return [t for t in turns if t[1] > t[0]]


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def map_clusters(voice: list[Turn], ui: list[Turn]) -> dict[str, str]:
    """cluster -> Teams name, when one name clearly dominates the cluster's speaking time."""
    votes: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    total: dict[str, float] = defaultdict(float)
    for v0, v1, c in voice:
        total[c] += v1 - v0
        for u0, u1, name in ui:
            if (ov := _overlap(v0, v1, u0, u1)) > 0:
                votes[c][name] += ov
    mapping: dict[str, str] = {}
    # Greedy by strongest evidence, so two clusters don't both claim the same person
    # unless the evidence really says so (one person can produce two clusters).
    for c in sorted(votes, key=lambda c: -max(votes[c].values())):
        name, secs = max(votes[c].items(), key=lambda kv: kv[1])
        if secs >= 0.3 * total[c]:
            mapping[c] = name
    return mapping


def _label_at(turns: list[Turn], t0: float, t1: float) -> str | None:
    best, best_ov = None, 0.0
    for s, e, lab in turns:
        if s > t1:
            break
        if (ov := _overlap(s, e, t0, t1)) > best_ov:
            best, best_ov = lab, ov
    if best is None:  # word in a gap: take the nearest turn within 1s
        mid = (t0 + t1) / 2
        near = min(turns, key=lambda tr: min(abs(tr[0] - mid), abs(tr[1] - mid)), default=None)
        if near and min(abs(near[0] - mid), abs(near[1] - mid)) < 1.0:
            best = near[2]
    return best


def label_words(words: list[dict], voice: list[Turn], ui: list[Turn]) -> tuple[list[dict], str]:
    """Adds 'speaker' to each word. Returns (words, method description)."""
    if voice:
        mapping = map_clusters(voice, ui) if ui else {}
        unnamed = sorted({c for *_, c in voice} - set(mapping))
        nice = {c: f"Speaker {i + 1}" for i, c in enumerate(unnamed)}
        turns = sorted(((s, e, mapping.get(c) or nice[c]) for s, e, c in voice))
        method = ("voice clustering, names matched from the Teams speaking indicator"
                  if mapping else "voice clustering; names unknown")
    elif ui:
        turns = sorted(ui)
        method = "Teams speaking indicator only (no voice clustering)"
    else:
        return words, "none (single unlabeled stream)"
    for w in words:
        w["speaker"] = _label_at(turns, w["start"], w["end"])
    _smooth(words)
    return words, method


def _smooth(words: list[dict], max_blip: int = 2, max_gap_s: float = 1.5) -> None:
    """Fix the two typical labeling glitches in place:
    - unlabeled words inside or next to someone's speech take that speaker;
    - a 1-2 word flip to another speaker inside one person's run is undone (A A B A -> A A A A)."""
    n = len(words)
    for i, w in enumerate(words):  # forward fill across short pauses
        if w["speaker"] is None and i and words[i - 1]["speaker"] and w["start"] - words[i - 1]["end"] < max_gap_s:
            w["speaker"] = words[i - 1]["speaker"]
    for i in range(n - 2, -1, -1):  # backward fill (e.g. speech before the indicator lit up)
        if words[i]["speaker"] is None and words[i + 1]["speaker"] and words[i + 1]["start"] - words[i]["end"] < max_gap_s:
            words[i]["speaker"] = words[i + 1]["speaker"]
    i = 0
    while i < n:  # undo short blips
        j = i
        while j < n and words[j]["speaker"] == words[i]["speaker"]:
            j += 1
        if 0 < i and j < n and j - i <= max_blip and words[i - 1]["speaker"] == words[j]["speaker"]:
            for k in range(i, j):
                words[k]["speaker"] = words[j]["speaker"]
        i = j
    for w in words:
        w["speaker"] = w["speaker"] or "Unknown"
