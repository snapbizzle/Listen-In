"""'Sign in for the bot': sign in to Teams once in a real browser window, then hand the
session to the Listen-In server so its bot can join meetings signed in as you.

The browser is Microsoft Edge (or Chrome) with a fresh temporary profile, so your
everyday browser profile is never touched. You type your password and MFA into
Microsoft's own page; Listen-In only keeps the resulting session (cookies + site
storage), which works like a password until Microsoft expires it.
"""

import asyncio
import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path

from app import teams_session

SIGNIN_URL = os.environ.get("LISTEN_IN_SIGNIN_URL", "https://teams.microsoft.com/v2/")

# True once Teams has stored a Microsoft account (MSAL) in its localStorage.
SIGNED_IN_JS = """() => Object.keys(localStorage).some(k => {
  try { const v = JSON.parse(localStorage.getItem(k)); return !!(v && v.username && v.homeAccountId); }
  catch (e) { return false; } })"""


class Cancelled(Exception):
    pass


async def _launch(pw):
    path = os.environ.get("LISTEN_IN_BROWSER_PATH")  # tests / unusual installs
    if path:
        return await pw.chromium.launch(headless=False, executable_path=path)
    last = None
    for channel in ("msedge", "chrome"):
        try:
            return await pw.chromium.launch(headless=False, channel=channel,
                                            args=["--no-first-run", "--no-default-browser-check"])
        except Exception as e:  # not installed
            last = e
    raise RuntimeError(f"Couldn't open Microsoft Edge or Google Chrome: {last}")


async def sign_in(on_status=lambda s: None, done: threading.Event | None = None,
                  cancel: threading.Event | None = None, timeout_s: float = 900, on_page=None) -> dict:
    """Open the browser, wait for the sign-in, return the session (a Playwright storage state).

    Finishes automatically once Teams has signed in; `done` lets the user finish early,
    `cancel` aborts. `on_page` is a test hook."""
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        browser = await _launch(pw)
        try:
            ctx = await browser.new_context(no_viewport=True)
            page = await ctx.new_page()
            await page.goto(SIGNIN_URL)
            on_status("Sign in to Teams in the browser window that just opened.")
            if on_page:
                await on_page(page)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_s
            while True:
                if cancel and cancel.is_set():
                    raise Cancelled()
                if not browser.is_connected() or page.is_closed():
                    raise Cancelled()
                if loop.time() > deadline:
                    raise TimeoutError("sign-in took too long")
                try:
                    signed = await page.evaluate(SIGNED_IN_JS)
                except Exception:  # mid-navigation
                    signed = False
                if signed or (done and done.is_set()):
                    break
                await asyncio.sleep(1)
            on_status("Signed in. Saving…")
            await asyncio.sleep(8)  # let Teams finish writing its tokens
            state = await ctx.storage_state(indexed_db=True)
            return teams_session.validate(state)
        finally:
            await browser.close()


def upload(state: dict, server: str, api_key: str) -> dict:
    """PUT the session to the Listen-In server. Returns the server's sign-in info."""
    url = server.rstrip("/") + "/bot/session"
    if not url.startswith("https://") and not url.startswith(("http://localhost", "http://127.0.0.1")):
        raise ValueError("the server address must start with https:// (the sign-in works like a password)")
    req = urllib.request.Request(url, data=json.dumps(state).encode(), method="PUT",
                                 headers={"Content-Type": "application/json", "X-API-Key": api_key})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"server said {e.code}: {detail}") from None


def save_locally(state: dict, dest: Path) -> Path:
    teams_session.save(state, dest)
    return dest
