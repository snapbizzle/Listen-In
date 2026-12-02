"""HTTP API + a minimal web page.

Auth: every request needs the API key, as an `X-API-Key` header or `?key=` (handy for downloads).
"""

import json
import logging
import re
import secrets
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, field_validator

from . import assemble, config, db, pipeline, teams_session
from .audio import convert_to_pcm

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("notetaker")

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    if not config.API_KEY:
        log.warning("API_KEY is not set: the API is open to anyone who can reach it")
    pipeline.recover_on_startup()
    yield


app = FastAPI(title="Listen-In", lifespan=lifespan)


def auth(request: Request) -> None:
    if not config.API_KEY:
        return
    key = request.headers.get("x-api-key") or request.query_params.get("key") or ""
    if not secrets.compare_digest(key, config.API_KEY):
        raise HTTPException(401, "missing or wrong API key")


class NewMeeting(BaseModel):
    url: str
    title: str | None = None
    bot_name: str | None = None
    join_at: datetime | None = None  # ISO 8601 with timezone; omit to join now
    as_guest: bool = False           # ignore the saved sign-in and join as an anonymous guest

    @field_validator("url")
    @classmethod
    def teams_url(cls, v: str) -> str:
        if not re.match(r"^https://(teams\.microsoft\.com|teams\.live\.com|teams\.cloud\.microsoft)/", v):
            raise ValueError("expected a Teams meeting link (https://teams.microsoft.com/... or teams.live.com/...)")
        return v

    @field_validator("join_at")
    @classmethod
    def aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("join_at needs a timezone, e.g. 2026-12-01T15:00:00-05:00")
        return v


def _public(m: dict) -> dict:
    d = pipeline.meeting_dir(m["id"])
    return m | {
        "live": pipeline.is_live(m["id"]),
        "has_transcript": (d / "transcript.md").exists(),
        "screens": len(list((d / "screens").glob("*.jpg"))) if (d / "screens").exists() else 0,
    }


def _get(mid: str) -> dict:
    m = db.get(mid)
    if not m:
        raise HTTPException(404, "no such meeting")
    return m


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (STATIC / "index.html").read_text()


@app.post("/meetings", dependencies=[Depends(auth)])
async def create_meeting(body: NewMeeting) -> dict:
    join_at = body.join_at.astimezone(timezone.utc).isoformat(timespec="seconds") if body.join_at else None
    join_as = "account" if teams_session.available() and not body.as_guest else "guest"
    m = db.create("teams", title=body.title, url=body.url, bot_name=body.bot_name, join_at=join_at,
                  join_as=join_as)
    pipeline.start_teams(m)
    return _public(m)


@app.post("/meetings/upload", dependencies=[Depends(auth)])
async def upload_recording(file: UploadFile = File(...), title: str = Form("")) -> dict:
    """Process an existing recording (any audio/video format ffmpeg reads). No Teams names or screens."""
    m = db.create("upload", title=title or Path(file.filename or "recording").stem)
    d = pipeline.meeting_dir(m["id"])
    src = d / f"upload{Path(file.filename or '').suffix}"
    with open(src, "wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        await convert_to_pcm(src, d / "audio.pcm")
    except RuntimeError as e:
        db.update(m["id"], status="failed", error=f"could not read audio: {e}")
        raise HTTPException(400, f"could not read audio: {e}")
    finally:
        src.unlink(missing_ok=True)
    db.update(m["id"], started_at=db.now())
    pipeline.start_processing(m["id"])
    return _public(db.get(m["id"]))


@app.get("/meetings", dependencies=[Depends(auth)])
def list_meetings() -> list[dict]:
    return [_public(m) for m in db.list_all()]


@app.get("/meetings/{mid}", dependencies=[Depends(auth)])
def get_meeting(mid: str) -> dict:
    return _public(_get(mid))


@app.post("/meetings/{mid}/stop", dependencies=[Depends(auth)])
async def stop_meeting(mid: str) -> dict:
    _get(mid)
    if not pipeline.stop(mid):
        raise HTTPException(409, "meeting has no live bot")
    return {"ok": True}


@app.post("/meetings/{mid}/reprocess", dependencies=[Depends(auth)])
async def reprocess(mid: str) -> dict:
    """Re-run transcription + speaker labeling on the saved recording."""
    _get(mid)
    if pipeline.is_live(mid):
        raise HTTPException(409, "bot is still in the meeting")
    if not (pipeline.meeting_dir(mid) / "audio.pcm").exists():
        raise HTTPException(409, "no recording saved for this meeting")
    pipeline.start_processing(mid)
    return {"ok": True}


@app.get("/meetings/{mid}/transcript.md", dependencies=[Depends(auth)])
def transcript_md(mid: str) -> PlainTextResponse:
    _get(mid)
    p = pipeline.meeting_dir(mid) / "transcript.md"
    if not p.exists():
        raise HTTPException(404, "transcript not ready")
    return PlainTextResponse(p.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")


@app.get("/meetings/{mid}/transcript.json", dependencies=[Depends(auth)])
def transcript_json(mid: str) -> FileResponse:
    _get(mid)
    p = pipeline.meeting_dir(mid) / "transcript.json"
    if not p.exists():
        raise HTTPException(404, "transcript not ready")
    return FileResponse(p, media_type="application/json")


@app.get("/meetings/{mid}/bundle.zip", dependencies=[Depends(auth)])
def bundle(mid: str) -> Response:
    m = _get(mid)
    d = pipeline.meeting_dir(mid)
    if not (d / "transcript.md").exists():
        raise HTTPException(404, "transcript not ready")
    date = (m.get("started_at") or m["created_at"])[:10]
    slug = re.sub(r"[^a-z0-9]+", "-", (m.get("title") or "meeting").lower()).strip("-")[:40] or "meeting"
    name = f"{date}_{slug}"
    return Response(assemble.bundle(d, name), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})


@app.get("/meetings/{mid}/files/{path:path}", dependencies=[Depends(auth)])
def meeting_file(mid: str, path: str) -> FileResponse:
    """Screens and debug screenshots, e.g. files/screens/001_00-00-12.jpg or files/debug/prejoin.png."""
    _get(mid)
    root = pipeline.meeting_dir(mid).resolve()
    p = (root / path).resolve()
    if not p.is_relative_to(root) or not p.is_file() or p.suffix not in (".jpg", ".png", ".html"):
        raise HTTPException(404, "no such file")
    return FileResponse(p)


@app.get("/bot/session", dependencies=[Depends(auth)])
def session_info() -> dict:
    """Whether the bot has a saved Teams sign-in, and for which account."""
    return teams_session.info()


@app.put("/bot/session", dependencies=[Depends(auth)])
async def session_upload(request: Request) -> dict:
    """Upload the sign-in saved by the desktop app ("Sign in for the bot"). JSON body."""
    body = await request.body()
    if len(body) > 20_000_000:
        raise HTTPException(413, "session file too large")
    try:
        state = teams_session.validate(json.loads(body))
    except (ValueError, teams_session.InvalidSession) as e:
        raise HTTPException(400, f"not a usable Teams sign-in: {e}")
    teams_session.save(state)
    log.info("saved Teams sign-in for %s", (teams_session.account(state) or {}).get("username"))
    return teams_session.info()


@app.delete("/bot/session", dependencies=[Depends(auth)])
def session_remove() -> dict:
    teams_session.remove()
    return {"present": False}


@app.delete("/meetings/{mid}", dependencies=[Depends(auth)])
async def delete_meeting(mid: str) -> dict:
    _get(mid)
    pipeline.stop(mid)
    shutil.rmtree(pipeline.meeting_dir(mid), ignore_errors=True)
    db.delete(mid)
    return {"ok": True}
