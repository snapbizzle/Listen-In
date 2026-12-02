from app import assemble, diarize


def words(*spec):
    """spec: (start, end, word) tuples."""
    return [{"start": s, "end": e, "word": f" {w}"} for s, e, w in spec]


def test_ui_turns_pairs_on_off_and_closes_open_turns():
    ev = [
        {"t": 1.0, "type": "speaker", "name": "Alice", "on": True},
        {"t": 4.0, "type": "speaker", "name": "Alice", "on": False},
        {"t": 5.0, "type": "speaker", "name": "Bob", "on": True},
        {"t": 2.0, "type": "chat", "text": "ignored"},
    ]
    assert diarize.ui_turns(ev, end_t=9.0) == [(1.0 - 0.4, 4.0 - 0.4, "Alice"), (5.0 - 0.4, 9.0, "Bob")]


def test_clusters_map_to_dominant_teams_name():
    voice = [(0, 5, "S0"), (5, 9, "S1"), (9, 12, "S0"), (12, 15, "S2")]
    ui = [(0.3, 5.2, "Alice"), (5.2, 8.0, "Bob"), (8.0, 8.6, "Alice"), (9.1, 12, "Alice")]
    m = diarize.map_clusters(voice, ui)
    assert m == {"S0": "Alice", "S1": "Bob"}  # S2 never lit a tile -> stays unnamed


def test_label_words_with_voice_clusters_names_and_numbers():
    voice = [(0, 5, "S0"), (5, 9, "S1"), (12, 15, "S2")]
    ui = [(0, 5, "Alice"), (5, 9, "Bob")]
    w = words((1, 2, "hi"), (6, 7, "hello"), (13, 14, "hey"))
    out, method = diarize.label_words(w, voice, ui)
    assert [x["speaker"] for x in out] == ["Alice", "Bob", "Speaker 1"]
    assert "voice clustering" in method


def test_ui_only_labeling_and_smoothing():
    ui = [(0, 3, "Alice"), (3.0, 3.3, "Bob"), (3.3, 8, "Alice")]
    w = words((0.1, 0.5, "a"), (1, 1.5, "b"), (3.05, 3.25, "blip"), (4, 4.5, "c"), (8.5, 8.8, "tail"))
    out, method = diarize.label_words(w, [], ui)
    # the 1-word Bob blip inside Alice's run is undone; "tail" (just past the turn) is filled forward
    assert [x["speaker"] for x in out] == ["Alice"] * 5
    assert "Teams" in method


def test_no_sources_leaves_words_unlabeled():
    w = words((0, 1, "x"))
    out, method = diarize.label_words(w, [], [])
    assert "speaker" not in out[0] and method.startswith("none")


def test_utterances_split_on_speaker_and_pause():
    w = words((0, 1, "Hello"), (1, 2, "there."), (5, 6, "Again."), (6, 7, "Bye."))
    for x, s in zip(w, ["A", "A", "A", "B"]):
        x["speaker"] = s
    u = assemble.utterances(w)
    assert [(x["speaker"], x["text"]) for x in u] == [("A", "Hello there."), ("A", "Again."), ("B", "Bye.")]
