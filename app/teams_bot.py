"""Joins a Microsoft Teams meeting as an anonymous guest and records it.

Flow: launcher page -> "continue in browser" -> pre-join (name, camera off)
-> lobby (wait to be admitted) -> in call (record audio + capture) -> leave.

Teams changes its DOM regularly. Every selector lives in SELECTORS below (and
in capture.py); if joining breaks, look at the screenshots in
data/meetings/<id>/debug/ and update the table.
"""

import asyncio
import re
import logging
import os
import time
from pathlib import Path

from playwright.async_api import Page, async_playwright

from . import config
from .audio import MeetingAudio
from .capture import Capture

log = logging.getLogger(__name__)

SELECTORS = {
    # Launcher page ("How do you want to join?")
    "continue_in_browser": [
        '[data-tid="joinOnWeb"]',
        'button:has-text("Continue on this browser")',
        'button:has-text("Join on the web instead")',
        'a:has-text("Continue on this browser")',
    ],
    # Pre-join screen
    "name_input": [
        '[data-tid="prejoin-display-name-input"]',
        'input[placeholder*="name" i]',
    ],
    "camera_off_button": [  # shown while the camera is on
        'button[aria-label*="Turn off camera"]', 'button[aria-label*="Turn camera off"]',
        'button[aria-label*="Turn off video"]', 'button[aria-label*="Turn video off"]',
        '[data-tid="toggle-video"]:checked:not([disabled])',
        '[data-tid="toggle-video"][aria-checked="true"]',
    ],
    "mic_off_button": [  # shown while the mic is on
        'button[aria-label*="Mute mic"]', 'button[aria-label*="Turn off microphone"]',
        '[data-tid="toggle-mute"]:checked:not([disabled])',
        '[data-tid="toggle-mute"][aria-checked="true"]',
    ],
    # The bot has no camera/mic, so Teams warns about it; dismissing it still joins
    # with computer audio (listen-only), which is what we want.
    "no_media_dialog": [
        'button:has-text("Continue without audio or video")',
        'button[aria-label*="Continue without audio"]',
    ],
    "computer_audio": [  # make sure we join with audio *output*, not "Don't use audio"
        'input[type="radio"][aria-label="Computer audio"]:not(:checked)',
    ],
    "speaker_off": [  # in-call speaker muted: turn it on, or we record silence
        'button[aria-label*="Turn speaker on"]', 'button[aria-label*="Speaker is off"]',
        'button[title="Speaker is off"]',
    ],
    "join_button": [
        '[data-tid="prejoin-join-button"]',
        'button:has-text("Join now")',
    ],
    # Waiting room
    "lobby": [
        'text=/someone will let you in shortly|should let you in soon|waiting for someone to let you in'
        '|waiting to be admitted|you.re in the lobby|request to join has been sent/i',
    ],
    # Present only while we're in the call
    "in_call": [
        'button#hangup-button',
        'button[data-tid="hangup-main-btn"]',
        'button[aria-label="Leave"]',
        '[role="toolbar"] button[aria-label*="Leave"]',
    ],
    # Terminal states
    "ended": [
        'text=/you.ve been removed from this meeting|you have been removed from this meeting'
        '|removed from meeting|meeting ended|meeting has ended|call ended/i',
        'text=/you were denied|denied your request|nobody responded to your request/i',
    ],
}

CHROME_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)


class JoinError(Exception):
    pass


async def _find(page: Page, key: str):
    """Return the first visible element matching any selector for `key`, else None."""
    for sel in SELECTORS[key]:
        loc = page.locator(sel).first
        try:
            if await loc.is_visible():
                return loc
        except Exception:
            pass
    return None


async def _wait_for(page: Page, keys: list[str], timeout_s: float,
                    stop: asyncio.Event | None = None) -> str | None:
    """Poll until one of `keys` is visible. Returns the key, or None on timeout/stop."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if stop and stop.is_set():
            return None
        for k in keys:
            if await _find(page, k):
                return k
        await asyncio.sleep(1)
    return None


def clean_name(name: str) -> str:
    """Teams rejects display names with characters other than letters, digits, spaces and - ' . _ @."""
    cleaned = re.sub(r"[^\w\s\-'.@]", "", name, flags=re.UNICODE).strip()
    return re.sub(r"\s+", " ", cleaned) or "Notetaker"


async def _dismiss(page: Page, key: str) -> bool:
    """Click the element for `key` if it's showing. Returns whether something was clicked."""
    el = await _find(page, key)
    if not el:
        return False
    try:
        await el.click(timeout=3000)
        await asyncio.sleep(0.5)
        return True
    except Exception:
        return False


async def _shot(page: Page, out_dir: Path, name: str) -> None:
    try:
        await page.screenshot(path=str(out_dir / "debug" / f"{name}.png"))
    except Exception:
        pass


async def run_bot(meeting_id: str, url: str, bot_name: str, out_dir: Path,
                  stop: asyncio.Event, on_status, on_recording) -> tuple[Path, str]:
    """Join, record until the meeting ends, leave.

    Returns (pcm_path, end_reason). Raises JoinError if we never got in.
    `on_status(status)` is called on state changes; `on_recording(epoch)` when audio starts.
    """
    (out_dir / "debug").mkdir(parents=True, exist_ok=True)
    pcm_path = out_dir / "audio.pcm"
    audio = MeetingAudio(meeting_id, pcm_path)
    await audio.create_sink()

    try:
        async with async_playwright() as pw:
            w, h = config.VIEWPORT
            browser = await pw.chromium.launch(
                headless=config.HEADLESS,
                executable_path=config.CHROMIUM_PATH,
                env={**os.environ, "PULSE_SINK": audio.sink},
                args=[
                    "--use-fake-ui-for-media-stream",  # auto-accept mic/cam prompts
                    "--autoplay-policy=no-user-gesture-required",
                    "--disable-dev-shm-usage",
                    "--no-sandbox",
                    f"--window-size={w},{h}",
                ],
            )
            ctx = await browser.new_context(
                user_agent=CHROME_UA,
                viewport={"width": w, "height": h},
                permissions=["microphone", "camera"],
            )
            page = await ctx.new_page()
            try:
                return await _session(page, url, bot_name, out_dir, audio, stop,
                                      on_status, on_recording)
            finally:
                await _shot(page, out_dir, "final")
                await browser.close()
    finally:
        await audio.stop()


async def _session(page: Page, url: str, bot_name: str, out_dir: Path, audio: MeetingAudio,
                   stop: asyncio.Event, on_status, on_recording) -> tuple[Path, str]:
    on_status("joining")
    await page.goto(url, wait_until="domcontentloaded", timeout=60_000)

    # 1. Launcher: choose the browser instead of the desktop app.
    hit = await _wait_for(page, ["continue_in_browser", "name_input"], 45)
    if hit == "continue_in_browser":
        await (await _find(page, "continue_in_browser")).click()

    # 2. Pre-join: set name, camera and mic off, join.
    if not await _wait_for(page, ["name_input", "no_media_dialog"], 60):
        await _shot(page, out_dir, "error_prejoin")
        raise JoinError("pre-join screen not found (see debug/error_prejoin.png)")
    # The no-media warning pops up a few seconds after the page renders: give it time,
    # then dismiss it (and again right before joining, in case it was late).
    await _wait_for(page, ["no_media_dialog"], 6)
    await _dismiss(page, "no_media_dialog")
    name = await _find(page, "name_input")
    if name:
        await name.fill(clean_name(bot_name))
    for key in ("camera_off_button", "mic_off_button", "computer_audio"):
        await _dismiss(page, key)
    await _dismiss(page, "no_media_dialog")
    await _shot(page, out_dir, "prejoin")
    join = await _find(page, "join_button")
    if not join:
        await _shot(page, out_dir, "error_join_button")
        raise JoinError("join button not found (see debug/error_join_button.png)")
    await asyncio.sleep(1.5)  # the button fades in; clicking mid-animation can be ignored
    if not await join.is_enabled():
        await _shot(page, out_dir, "error_join_disabled")
        raise JoinError("join button is disabled (see debug/error_join_disabled.png)")
    await join.click()

    # 3. Lobby: wait to be admitted.
    hit = await _wait_for(page, ["in_call", "lobby", "ended"], 60, stop)
    if hit == "lobby":
        on_status("waiting_lobby")
        hit = await _wait_for(page, ["in_call", "ended"], config.LOBBY_TIMEOUT_S, stop)
    if hit != "in_call":
        await _shot(page, out_dir, "error_not_admitted")
        if stop.is_set():
            raise JoinError("stopped before being admitted")
        raise JoinError("not admitted to the meeting (see debug/error_not_admitted.png)")

    # 4. In the call: record audio and capture speakers/chat/screens until it ends.
    await _dismiss(page, "speaker_off")
    on_status("recording")
    rec_start = await audio.start_recording()
    on_recording(rec_start)
    capture = Capture(page, out_dir, rec_start)
    try:
        await capture.start()
    except Exception:
        log.exception("capture failed to start; recording audio only")
    try:
        reason = await _monitor(page, audio, stop)
    finally:
        await capture.stop()
    log.info("leaving meeting: %s", reason)

    leave = await _find(page, "in_call")
    if leave:
        try:
            await leave.click(timeout=5000)
            await asyncio.sleep(2)
        except Exception:
            pass
    return audio.out_path, reason


async def _monitor(page: Page, audio: MeetingAudio, stop: asyncio.Event) -> str:
    started = time.monotonic()
    last_sound = time.monotonic()
    missing_since: float | None = None
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
            return "stopped by user"
        except asyncio.TimeoutError:
            pass

        now = time.monotonic()
        if now - started > config.MAX_MEETING_S:
            return "max duration reached"
        if not audio.new_audio_is_silent():
            last_sound = now
        elif now - last_sound > config.SILENCE_TIMEOUT_S:
            return f"silent for {config.SILENCE_TIMEOUT_S}s"
        if page.is_closed() or await _find(page, "ended"):
            return "meeting ended"
        # Leave button gone for 30s+ means we're no longer in the call.
        if await _find(page, "in_call"):
            missing_since = None
        elif missing_since is None:
            missing_since = now
        elif now - missing_since > 30:
            return "call controls disappeared"
