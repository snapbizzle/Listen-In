"""Voice clustering: which stretches of the meeting audio came from the same voice.

Uses sherpa-onnx (pyannote's segmentation model + a WeSpeaker embedding, both ONNX):
small (~33 MB of models, downloaded on first use), CPU-only, no account or token.
"""

import logging
import os
import threading

import numpy as np

from . import config

log = logging.getLogger(__name__)

Turn = tuple[float, float, str]  # (start, end, cluster label)

_SHERPA_URLS = {
    "segmentation.tar.bz2": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                            "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "embedding.onnx": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                      "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
}
_sherpa = None
_lock = threading.Lock()


def _models() -> tuple[str, str]:
    """Download the two models on first use. Returns (segmentation, embedding) paths."""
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


def warm_up() -> None:
    """Download/load the models ahead of the first meeting."""
    voice_turns(np.zeros(config.SAMPLE_RATE, np.float32))


def voice_turns(audio: np.ndarray) -> list[Turn]:
    """Blocking. Voice clusters as (start, end, "S00"/"S01"/...) turns, sorted by start."""
    global _sherpa
    with _lock:
        import sherpa_onnx as so
        if _sherpa is None:
            seg, emb = _models()
            threads = max(1, min(4, (os.cpu_count() or 2) - 1))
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
        return [(s.start, s.end, f"S{s.speaker:02d}") for s in result]


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def label_at(turns: list[Turn], t0: float, t1: float) -> str | None:
    """Label of the turn overlapping [t0, t1] most; else the nearest turn within 1 s; else None."""
    best, best_ov = None, 0.0
    for s, e, lab in turns:
        if s > t1:
            break
        if (ov := _overlap(s, e, t0, t1)) > best_ov:
            best, best_ov = lab, ov
    if best is None:
        mid = (t0 + t1) / 2
        near = min(turns, key=lambda tr: min(abs(tr[0] - mid), abs(tr[1] - mid)), default=None)
        if near and min(abs(near[0] - mid), abs(near[1] - mid)) < 1.0:
            best = near[2]
    return best


def smooth(words: list[dict], max_blip: int = 2, max_gap_s: float = 1.5) -> None:
    """Fix the two typical labeling glitches in place:
    - unlabeled words inside or next to someone's speech take that speaker;
    - a 1-2 word flip to another speaker inside one person's run is undone (A A B A -> A A A A)."""
    n = len(words)
    for i, w in enumerate(words):  # forward fill across short pauses
        if w["speaker"] is None and i and words[i - 1]["speaker"] and w["start"] - words[i - 1]["end"] < max_gap_s:
            w["speaker"] = words[i - 1]["speaker"]
    for i in range(n - 2, -1, -1):  # backward fill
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
