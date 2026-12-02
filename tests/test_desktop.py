import numpy as np

from desktop.process import FRAME, SR, align, clean_mix, echo_lag, frame_rms, label_words, you_mask

rng = np.random.default_rng(0)


def speech(seconds: float, level: float) -> np.ndarray:
    """Speech-like signal: noise with a syllable-rate (4 Hz) envelope."""
    t = np.arange(int(seconds * SR)) / SR
    env = 0.6 + 0.4 * np.sin(2 * np.pi * 4 * t) ** 2
    return (rng.standard_normal(len(t)) * level * env).astype(np.float32)


def laptop_call(echo_gain: float, delay_s: float = 0.06):
    """0-4 s others talk, 4-7 s you talk, 7-10 s others again. The mic hears your voice,
    a delayed, quieter copy of the meeting (laptop speakers), and a little room noise."""
    n = 10 * SR
    meeting = np.zeros(n, np.float32)
    you = np.zeros(n, np.float32)
    meeting[0:4 * SR] = speech(4, 0.1)
    meeting[7 * SR:10 * SR] = speech(3, 0.1)
    you[4 * SR:7 * SR] = speech(3, 0.05)
    d = int(delay_s * SR)
    echo = np.zeros(n, np.float32)
    echo[d:] = meeting[:-d] * echo_gain
    mic = you + echo + rng.standard_normal(n).astype(np.float32) * 0.0005
    return mic, meeting, you


def frac(mask, a, b):
    return float(mask[int(a * 50):int(b * 50)].mean())


def test_gate_opens_for_you_and_stays_shut_for_echo_on_laptop_speakers():
    mic, meeting, _ = laptop_call(echo_gain=0.3)  # strong echo: mic hears others at 30%
    mask, coupling = you_mask(mic, meeting)
    assert 0.15 < coupling < 0.6
    assert frac(mask, 4.4, 6.6) > 0.95   # you talking: open
    assert frac(mask, 0.5, 3.5) < 0.05   # others talking, only echo on the mic: shut
    assert frac(mask, 7.5, 9.5) < 0.05


def test_gate_with_headset_is_a_noise_gate():
    mic, meeting, _ = laptop_call(echo_gain=0.0)
    mask, coupling = you_mask(mic, meeting)
    assert coupling < 0.05
    assert frac(mask, 4.4, 6.6) > 0.95
    assert frac(mask, 0.5, 3.5) < 0.05


def test_clean_mix_drops_the_echo():
    mic, meeting, you = laptop_call(echo_gain=0.3)
    mask, _ = you_mask(mic, meeting)
    mix = clean_mix(mic, meeting, mask)
    # While others talk, the mix should be just the (scaled) meeting track: no delayed copy.
    seg = slice(1 * SR, 3 * SR)
    scale = np.dot(mix[seg], meeting[seg]) / np.dot(meeting[seg], meeting[seg])
    residual = mix[seg] - scale * meeting[seg]
    assert np.sqrt(np.mean(residual ** 2)) < 0.01 * np.sqrt(np.mean(mix[seg] ** 2))
    # And your voice is in it, at a level comparable to the others'.
    r = frame_rms(mix)
    yours, theirs = np.median(r[int(4.5 * 50):int(6.5 * 50)]), np.median(r[50:150])
    assert 0.5 < yours / theirs < 2.0


def test_words_are_attributed_by_the_gate_and_voice_clusters():
    mic, meeting, _ = laptop_call(echo_gain=0.3)
    mask, _ = you_mask(mic, meeting)
    w = [{"start": 1.0, "end": 1.4, "word": " their"},
         {"start": 5.0, "end": 5.4, "word": " mine"},
         {"start": 8.0, "end": 8.4, "word": " other"}]
    voice = [(0.0, 4.0, "S00"), (7.0, 10.0, "S01")]
    out = label_words(w, mask, "Bryce", voice)
    assert [x["speaker"] for x in out] == ["Speaker 1", "Bryce", "Speaker 2"]


def test_without_clustering_others_are_grouped():
    mic, meeting, _ = laptop_call(echo_gain=0.3)
    mask, _ = you_mask(mic, meeting)
    out = label_words([{"start": 1.0, "end": 1.5, "word": " yo"}], mask, "Me", [])
    assert out[0]["speaker"] == "Others"


def test_misaligned_tracks_are_lined_up_from_the_echo():
    # Devices captured with different delays: the mic track came out 0.7 s *ahead*.
    mic, meeting, _ = laptop_call(echo_gain=0.3)
    early = int(0.7 * SR)
    mic_early = np.concatenate([mic[early:], np.zeros(early, np.float32)])
    lag, strength = echo_lag(mic_early, meeting)
    assert strength > 10
    assert abs(lag / SR - (0.06 - 0.7)) < 0.04   # the real echo delay minus the capture offset
    mask, _ = you_mask(align(mic_early, lag), meeting)
    assert frac(mask, 4.4, 6.0) > 0.95 and frac(mask, 0.5, 3.5) < 0.05


def test_no_echo_means_no_shift():
    mic, meeting, _ = laptop_call(echo_gain=0.0)
    lag, _ = echo_lag(mic, meeting)
    assert lag == 0


def test_frame_constants():
    assert FRAME * 50 == SR
