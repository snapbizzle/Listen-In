from core import assemble, diarize


def words(*spec):
    """spec: (start, end, word) tuples."""
    return [{"start": s, "end": e, "word": f" {w}"} for s, e, w in spec]


def test_label_at_prefers_overlap_then_nearest():
    turns = [(0.0, 2.0, "S00"), (2.0, 5.0, "S01")]
    assert diarize.label_at(turns, 0.5, 1.0) == "S00"
    assert diarize.label_at(turns, 1.8, 2.6) == "S01"      # more overlap with the second turn
    assert diarize.label_at(turns, 5.4, 5.6) == "S01"      # just past the end: nearest within 1 s
    assert diarize.label_at(turns, 9.0, 9.5) is None       # nowhere near any turn


def test_smooth_fills_gaps_and_undoes_blips():
    w = words((0, 1, "a"), (1, 2, "b"), (2, 2.2, "blip"), (2.3, 3, "c"), (3.2, 3.5, "tail"))
    for x, s in zip(w, ["A", "A", "B", "A", None]):
        x["speaker"] = s
    diarize.smooth(w)
    assert [x["speaker"] for x in w] == ["A"] * 5


def test_smooth_leaves_far_unlabeled_words_unknown():
    w = words((0, 1, "a"), (10, 11, "lonely"))
    w[0]["speaker"], w[1]["speaker"] = "A", None
    diarize.smooth(w)
    assert [x["speaker"] for x in w] == ["A", "Unknown"]


def test_utterances_split_on_speaker_and_pause():
    w = words((0, 1, "Hello"), (1, 2, "there."), (5, 6, "Again."), (6, 7, "Bye."))
    for x, s in zip(w, ["A", "A", "A", "B"]):
        x["speaker"] = s
    u = assemble.utterances(w)
    assert [(x["speaker"], x["text"]) for x in u] == [("A", "Hello there."), ("A", "Again."), ("B", "Bye.")]
