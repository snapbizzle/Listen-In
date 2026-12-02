from PIL import Image, ImageDraw

import pytest

from app import assemble, timeline


def slide(text: str) -> Image.Image:
    """A fake slide: one block per character, placed by the character, so different labels differ."""
    img = Image.new("RGB", (800, 450), "white")
    d = ImageDraw.Draw(img)
    for i, ch in enumerate(text):
        x, y = 20 + (i % 10) * 75, 20 + (ord(ch) % 6) * 70
        d.rectangle((x, y, x + 60, y + 50), fill="black")
    return img


def run_frames(frames, monkeypatch, step_s=3.0):
    """Feed screen samples through ScreenKeeper with a fake clock; return saved labels."""
    keeper = object.__new__(timeline.ScreenKeeper)
    keeper.threshold = 0.01
    keeper.reset()
    saved, clock = [], [0.0]
    keeper._save = lambda img: saved.append(img.info["label"])
    monkeypatch.setattr(timeline.time, "time", lambda: clock[0])
    for label in frames:
        img = slide(label)
        img.info["label"] = label
        keeper.consider(img)
        clock[0] += step_s
    return saved


def test_keeps_one_frame_per_settled_slide(monkeypatch):
    # each slide is shown for a few samples; transitions show a half-drawn mix
    seq = ["A", "A", "A", "AB", "B", "B", "BBC", "C", "C"]
    assert run_frames(seq, monkeypatch) == ["A", "B", "C"]


def test_never_settling_screen_still_sampled(monkeypatch):
    seq = ["ABCDEF"[i % 6] * (i % 7 + 1) for i in range(30)]  # different every sample, 90 s
    saved = run_frames(seq, monkeypatch)
    assert 2 <= len(saved) <= 4  # about one per UNSETTLED_MAX_S, not one per sample


def test_roster_headers_filtered():
    capture = pytest.importorskip("app.capture")  # needs playwright (the bot), not the desktop app
    for header in ("In this meeting (2)", "Invited (1)", "In the lobby (3)"):
        assert capture.ROSTER_HEADER.search(header)
    assert not capture.ROSTER_HEADER.search("Bryce Marquardt")


def test_same_speaker_pause_mid_sentence_stays_one_paragraph():
    w = [{"start": 0, "end": 1, "word": " It", "speaker": "A"},
         {"start": 4, "end": 5, "word": " says", "speaker": "A"},     # 3 s pause, sentence not finished
         {"start": 5, "end": 6, "word": " hi.", "speaker": "A"},
         {"start": 9, "end": 10, "word": " Next", "speaker": "A"}]    # 3 s pause after a full stop
    u = assemble.utterances(w)
    assert [x["text"] for x in u] == ["It says hi.", "Next"]
