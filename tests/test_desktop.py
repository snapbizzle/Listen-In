import numpy as np

from desktop.process import label_words

SR = 16000


def test_mic_words_are_me_and_meeting_words_are_clustered():
    n = SR * 6
    mic, meeting = np.zeros(n, np.float32), np.zeros(n, np.float32)
    mic[0:SR * 2] = 0.2          # I talk 0-2 s
    meeting[0:SR * 2] = 0.01     # (my voice doesn't come back through the meeting)
    meeting[SR * 2:SR * 6] = 0.2  # others talk 2-6 s
    mic[SR * 2:SR * 6] = 0.02    # laptop mic picks up the speakers faintly (echo)
    words = [{"start": 0.5, "end": 1.0, "word": " hi"},
             {"start": 2.5, "end": 3.0, "word": " hello"},
             {"start": 4.5, "end": 5.0, "word": " there"}]
    voice = [(2.0, 4.0, "S00"), (4.0, 6.0, "S01")]
    out = label_words(words, mic, meeting, "Bryce", voice)
    assert [w["speaker"] for w in out] == ["Bryce", "Speaker 1", "Speaker 2"]


def test_without_clustering_others_are_grouped():
    n = SR * 4
    mic, meeting = np.zeros(n, np.float32), np.zeros(n, np.float32)
    meeting[:] = 0.2
    out = label_words([{"start": 1.0, "end": 1.5, "word": " yo"}], mic, meeting, "Me", [])
    assert out[0]["speaker"] == "Others"
