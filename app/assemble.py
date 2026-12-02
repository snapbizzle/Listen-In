"""Builds the per-meeting dataset: transcript.md (for Claude), transcript.json, screens/."""

import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import config

SENTENCE_GAP_S = 2.0   # same speaker: a pause this long after a finished sentence starts a new paragraph
LONG_GAP_S = 8.0       # ...and this long starts one even mid-sentence
MAX_UTTERANCE_S = 90   # split long monologues at the next sentence end
_SENTENCE_END = (".", "?", "!")
SOURCES = {
    "teams": "Microsoft Teams meeting (Listen-In bot)",
    "local": "Microsoft Teams meeting (recorded on the participant's computer)",
    "upload": "Uploaded recording",
}
_ROSTER_HEADER = re.compile(r"\(\d+\)\s*$")  # "In this meeting (2)" from older event logs


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def ts(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _dur(sec: float) -> str:
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m" if h else (f"{m}m {s}s" if m else f"{s}s")


def utterances(words: list[dict]) -> list[dict]:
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
          speaker_method: str, language: str) -> None:
    utts = utterances(words)
    chat = [e for e in events if e["type"] == "chat"]
    screens = [e for e in events if e["type"] == "screen" and (out_dir / e["file"]).exists()]

    # Participants: everyone seen anywhere, with speaking time.
    talk: dict[str, float] = defaultdict(float)
    for u in utts:
        if u["speaker"]:
            talk[u["speaker"]] += u["end"] - u["start"]
    seen: dict[str, set[str]] = defaultdict(set)
    for e in events:
        if e["type"] == "participant":
            seen[e["name"]].add(e["via"])
    bots = {_norm(meta.get("bot_name") or ""), _norm(config.BOT_NAME)} - {""}
    names = [n for n in sorted(set(talk) | set(seen), key=lambda n: -talk.get(n, 0))
             if n and n != "Unknown" and _norm(n) not in bots and not _ROSTER_HEADER.search(n)]
    participants = [{"name": n, "speaking_s": round(talk.get(n, 0)), "seen_via": sorted(seen.get(n, []))}
                    for n in names]

    # Timeline: speech, chat and screen changes in one stream.
    timeline = [("speech", u["start"], u) for u in utts]
    timeline += [("chat", e["t"], e) for e in chat]
    timeline += [("screen", e["t"], e) for e in screens]
    timeline += [("share", e["t"], e) for e in events if e["type"] in ("screen_share_start", "screen_share_end")]
    order = {"share": 0, "screen": 1, "chat": 2, "speech": 3}  # tie-break within the same moment
    timeline.sort(key=lambda x: (x[1], order[x[0]] if not (x[0] == "share" and x[2]["type"].endswith("end")) else 4))

    title = meta.get("title") or "Meeting"
    started = meta.get("started_at")
    date = datetime.fromisoformat(started).strftime("%Y-%m-%d %H:%M UTC") if started else "unknown"

    md = [f"# {title}", "",
          "| | |", "|---|---|",
          f"| Date | {date} |",
          f"| Duration | {_dur(meta.get('duration_s') or 0)} |",
          f"| Source | {SOURCES.get(meta.get('source'), 'Recording')} |",
          f"| Language | {language or 'unknown'} |",
          f"| Speaker labels | {speaker_method} |",
          f"| Chat messages | {len(chat)} |",
          f"| Screen captures | {len(screens)} (in `screens/`) |",
          "",
          "> **About this transcript.** It was generated automatically. Speech was transcribed by "
          "Whisper and may contain misheard words, especially names and jargon. Times are "
          "`[HH:MM:SS]` from the start of the recording. How speakers were labeled is listed "
          "under *Speaker labels* above; `Speaker N` is a voice that could not be matched to a "
          "name, and attribution can be wrong during crosstalk. "
          "`[CHAT]` lines are messages from the meeting chat. `[SCREEN]` lines mark a change in "
          "the shared screen and name the image file showing it.",
          ""]

    if participants:
        md += ["## Participants", ""]
        for p in participants:
            spoke = f"spoke {_dur(p['speaking_s'])}" if p["speaking_s"] else "did not speak (or not identified)"
            md.append(f"- **{p['name']}**: {spoke}")
        md.append("")

    md += ["## Transcript", ""]
    for kind, t, e in timeline:
        if kind == "speech":
            who = e.get("speaker")
            md.append(f"**[{ts(t)}] {who}:** {e['text']}" if who else f"**[{ts(t)}]** {e['text']}")
        elif kind == "chat":
            sender = e.get("sender") or "Someone"
            text = e["text"].replace("\n", " \n> ")
            when = ts(t) if t >= 0 else "before recording"
            md.append(f"> **[{when}] [CHAT] {sender}:** {text}")
        elif kind == "screen":
            md.append(f"*[{ts(t)}] [SCREEN] Shared screen changed: see `{e['file']}`*")
        elif kind == "share":
            started_share = e["type"] == "screen_share_start"
            md.append(f"*[{ts(t)}] [SCREEN] Screen sharing {'started' if started_share else 'stopped'}*")
        md.append("")

    (out_dir / "transcript.md").write_text("\n".join(md), encoding="utf-8")

    data = {
        "meeting": {k: meta.get(k) for k in ("id", "title", "source", "url", "started_at", "duration_s")}
        | {"language": language, "speaker_method": speaker_method},
        "participants": participants,
        "utterances": utts,
        "chat": [{"t": e["t"], "sender": e.get("sender"), "sent_at": e.get("sent_at"), "text": e["text"]}
                 for e in chat],
        "screens": [{"t": e["t"], "file": e["file"]} for e in screens],
    }
    (out_dir / "transcript.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def bundle(out_dir: Path, name: str) -> bytes:
    """Zip of transcript.md, transcript.json and screens/ — what you hand to Claude."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("transcript.md", "transcript.json"):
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
