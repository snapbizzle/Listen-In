"""Builds the per-meeting dataset: transcript.md (for Claude), transcript.json, screens/, and a zip."""

import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

SENTENCE_GAP_S = 2.0   # same speaker: a pause this long after a finished sentence starts a new paragraph
LONG_GAP_S = 8.0       # ...and this long starts one even mid-sentence
MAX_UTTERANCE_S = 90   # split long monologues at the next sentence end
_SENTENCE_END = (".", "?", "!")


def ts(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _dur(sec: float) -> str:
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m" if h else (f"{m}m {s}s" if m else f"{s}s")


def utterances(words: list[dict]) -> list[dict]:
    """Group labeled words into paragraphs: one per speaker turn, split on long pauses."""
    out: list[dict] = []
    cur: dict | None = None
    for w in words:
        spk = w.get("speaker")
        if cur is None or spk != cur["speaker"]:
            start_new = True
        else:
            gap = w["start"] - cur["end"]
            ended = cur["text"].rstrip().endswith(_SENTENCE_END)
            start_new = (gap > LONG_GAP_S or (ended and gap > SENTENCE_GAP_S)
                         or (ended and w["start"] - cur["start"] > MAX_UTTERANCE_S))
        if start_new:
            cur = {"start": w["start"], "end": w["end"], "speaker": spk, "text": ""}
            out.append(cur)
        cur["text"] += w["word"]
        cur["end"] = w["end"]
    for u in out:
        u["text"] = u["text"].strip()
    return [u for u in out if u["text"]]


def build(out_dir: Path, meta: dict, words: list[dict], events: list[dict],
          speaker_method: str, language: str, notes: str = "") -> None:
    """notes: Markdown typed by the user during/after the meeting (may be empty)."""
    utts = utterances(words)
    screens = [e for e in events if e["type"] == "screen" and (out_dir / e["file"]).exists()]

    talk: dict[str, float] = defaultdict(float)
    for u in utts:
        if u["speaker"] and u["speaker"] != "Unknown":
            talk[u["speaker"]] += u["end"] - u["start"]
    participants = [{"name": n, "speaking_s": round(s)} for n, s in sorted(talk.items(), key=lambda kv: -kv[1])]

    timeline = [("screen", e["t"], e) for e in screens] + [("speech", u["start"], u) for u in utts]
    timeline.sort(key=lambda x: (x[1], x[0] == "speech"))  # a screen change before speech at the same moment

    title = meta.get("title") or "Meeting"
    started = meta.get("started_at")
    date = datetime.fromisoformat(started).strftime("%Y-%m-%d %H:%M UTC") if started else "unknown"

    md = [f"# {title}", "",
          "| | |", "|---|---|",
          f"| Date | {date} |",
          f"| Duration | {_dur(meta.get('duration_s') or 0)} |",
          "| Source | Microsoft Teams meeting, recorded on the participant's computer |",
          f"| Language | {language or 'unknown'} |",
          f"| Speaker labels | {speaker_method} |",
          f"| Screen captures | {len(screens)} (in `screens/`) |",
          "",
          "> **About this transcript.** It was generated automatically. Speech was transcribed by "
          "Whisper and may contain misheard words, especially names and jargon. Times are "
          "`[HH:MM:SS]` from the start of the recording. How speakers were labeled is listed "
          "under *Speaker labels* above; `Speaker N` is a voice whose name isn't known, and "
          "attribution can be wrong when people talk over each other. `[SCREEN]` lines mark a "
          "change on screen and name the image file showing it."
          + (" *My notes* were typed by the person who recorded the meeting, during or right after "
             "it; treat them as their own account." if notes.strip() else ""),
          ""]

    if notes.strip():
        # the user's own headings sit under "## My notes": "# x" -> "### x"
        nested = re.sub(r"^(#{1,4}) ", r"##\1 ", notes.strip(), flags=re.MULTILINE)
        md += ["## My notes", "", nested, ""]

    if participants:
        md += ["## Speakers", ""]
        md += [f"- **{p['name']}**: spoke {_dur(p['speaking_s'])}" for p in participants]
        md.append("")

    md += ["## Transcript", ""]
    if not utts:
        md += ["*(No speech was recorded.)*", ""]
    for kind, t, e in timeline:
        if kind == "speech":
            who = e.get("speaker")
            md.append(f"**[{ts(t)}] {who}:** {e['text']}" if who else f"**[{ts(t)}]** {e['text']}")
        else:
            md.append(f"*[{ts(t)}] [SCREEN] Screen changed: see `{e['file']}`*")
        md.append("")

    (out_dir / "transcript.md").write_text("\n".join(md), encoding="utf-8")

    data = {
        "meeting": {k: meta.get(k) for k in ("id", "title", "started_at", "duration_s")}
        | {"language": language, "speaker_method": speaker_method},
        "speakers": participants,
        "utterances": utts,
        "screens": [{"t": e["t"], "file": e["file"]} for e in screens],
        "notes": notes.strip(),
    }
    (out_dir / "transcript.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def bundle(out_dir: Path, name: str) -> bytes:
    """Zip of transcript.md, transcript.json, notes.md and screens/ — what you hand to Claude."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("transcript.md", "transcript.json", "notes.md"):
            if (out_dir / f).exists():
                z.write(out_dir / f, f"{name}/{f}")
        for img in sorted((out_dir / "screens").glob("*.jpg")) if (out_dir / "screens").exists() else []:
            z.write(img, f"{name}/screens/{img.name}")
    return buf.getvalue()


def load_events(out_dir: Path) -> list[dict]:
    p = out_dir / "events.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
