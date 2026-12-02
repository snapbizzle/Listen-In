"""The bot's saved Teams sign-in (a Playwright storage state: cookies, localStorage, IndexedDB).

It is created by the desktop app's "Sign in for the bot" button, where you sign in
normally (MFA included), and uploaded to the server. Treat the file like a password:
anyone who has it can use Teams as you until Microsoft expires the session.
"""

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import config


class InvalidSession(ValueError):
    pass


def validate(state: dict) -> dict:
    """Basic shape check of an uploaded storage state; returns it unchanged."""
    if not isinstance(state, dict) or not isinstance(state.get("cookies"), list) \
            or not isinstance(state.get("origins"), list):
        raise InvalidSession("not a browser session file (expected cookies and origins)")
    if not account(state):
        raise InvalidSession("the session doesn't contain a Microsoft sign-in; sign in to Teams first")
    return state


def account(state: dict) -> dict | None:
    """{"username", "name"} of the signed-in Microsoft account, read from MSAL's localStorage entries."""
    for origin in state.get("origins", []):
        for item in origin.get("localStorage", []):
            v = item.get("value", "")
            if '"username"' not in v:
                continue
            try:
                obj = json.loads(v)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("username") and obj.get("homeAccountId"):
                return {"username": obj["username"], "name": obj.get("name") or obj["username"]}
    return None


def path() -> Path:
    return config.TEAMS_SESSION_PATH


def save(state: dict, dest: Path | None = None) -> None:
    """Atomically write the session, readable only by this user."""
    dest = dest or path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dest.parent, 0o700)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".session-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def info() -> dict:
    """What the web page shows: whether a session is saved, for whom, and when."""
    p = path()
    if not p.exists():
        return {"present": False}
    try:
        acct = account(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        acct = None
    saved = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    return {"present": True, "account": acct, "saved_at": saved}


def available() -> bool:
    return path().exists()


def remove() -> None:
    path().unlink(missing_ok=True)
