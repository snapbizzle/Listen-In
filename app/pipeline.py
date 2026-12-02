"""Runs a meeting end to end: (wait) -> join & record -> transcribe -> diarize -> assemble."""

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path

from . import assemble, config, db, diarize
from .audio import load_pcm
from .teams_bot import JoinError, run_bot
from .transcribe import transcribe

log = logging.getLogger(__name__)

# meeting id -> stop event, for meetings with a live bot (or waiting to join)
_stops: dict[str, asyncio.Event] = {}
_tasks: set[asyncio.Task] = set()


def meeting_dir(mid: str) -> Path:
    d = config.DATA_DIR / "meetings" / mid
    d.mkdir(parents=True, exist_ok=True)
    return d


def _spawn(coro) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


def start_teams(m: dict) -> None:
    _stops[m["id"]] = asyncio.Event()
    _spawn(_run_teams(m))


def start_processing(mid: str) -> None:
    _spawn(process(mid))


def stop(mid: str) -> bool:
    ev = _stops.get(mid)
    if ev:
        ev.set()
        return True
    return False


def is_live(mid: str) -> bool:
    return mid in _stops


async def _run_teams(m: dict) -> None:
    mid = m["id"]
    stop_ev = _stops[mid]
    try:
        if m.get("join_at"):
            wait = (datetime.fromisoformat(m["join_at"]) - datetime.now(timezone.utc)).total_seconds()
            if wait > 0:
                db.update(mid, status="scheduled")
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=wait)
                    db.update(mid, status="cancelled", ended_at=db.now())
                    return
                except asyncio.TimeoutError:
                    pass

        def on_recording(epoch: float) -> None:
            db.update(mid, started_at=datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds"))

        try:
            pcm, reason = await run_bot(
                mid, m["url"], m["bot_name"] or config.BOT_NAME, meeting_dir(mid), stop_ev,
                on_status=lambda s: db.update(mid, status=s), on_recording=on_recording,
                use_session=m.get("join_as") == "account",
                on_note=lambda note: db.update(mid, join_as="guest", note=note))
        except JoinError as e:
            db.update(mid, status="failed", error=str(e), ended_at=db.now())
            return
        log.info("meeting %s: left because: %s", mid, reason)
        db.update(mid, ended_at=db.now())
    except Exception as e:
        log.exception("meeting %s: bot crashed", mid)
        db.update(mid, status="failed", error=f"bot error: {e}", ended_at=db.now())
        if not (meeting_dir(mid) / "audio.pcm").exists():
            return
    finally:
        _stops.pop(mid, None)

    await process(mid)


async def process(mid: str) -> None:
    """Turn data/meetings/<id>/audio.pcm (+ events.jsonl) into transcript.md/.json.
    Safe to re-run, e.g. after changing the Whisper model or adding HF_TOKEN."""
    out = meeting_dir(mid)
    pcm = out / "audio.pcm"
    try:
        audio = load_pcm(pcm) if pcm.exists() else None
        duration = len(audio) / config.SAMPLE_RATE if audio is not None else 0
        db.update(mid, duration_s=duration)
        if duration < 5:
            db.update(mid, status="failed", error="no audio was recorded")
            return

        db.update(mid, status="transcribing", error=None)
        words, language = await asyncio.to_thread(transcribe, audio)
        if not words:
            db.update(mid, status="failed", error="no speech detected")
            return

        db.update(mid, status="diarizing")
        events = assemble.load_events(out)
        try:
            voice = await asyncio.to_thread(diarize.voice_turns, audio)
        except Exception as e:
            log.exception("meeting %s: pyannote failed; continuing without it", mid)
            voice = []
            db.update(mid, error=f"voice clustering failed: {e}")
        words, method = diarize.label_words(words, voice, diarize.ui_turns(events, duration))

        assemble.build(out, db.get(mid), words, events, method, language)
        db.update(mid, status="done")
    except Exception as e:
        log.exception("meeting %s: processing failed", mid)
        db.update(mid, status="failed", error=f"{type(e).__name__}: {e}")


def recover_on_startup() -> None:
    """Re-arm scheduled meetings; anything mid-flight when the server died gets reprocessed or failed."""
    for m in db.by_status("queued", "scheduled"):
        if m["source"] == "teams":
            start_teams(m)
    for m in db.by_status("joining", "waiting_lobby", "recording", "transcribing", "diarizing"):
        if (meeting_dir(m["id"]) / "audio.pcm").exists():
            start_processing(m["id"])
        else:
            db.update(m["id"], status="failed", error="server restarted during the meeting")
