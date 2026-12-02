"""Everything the bot observes in the Teams page while recording, besides audio.

- Speakers: an in-page sampler watches participant tiles for Teams' "speaking"
  outline and logs on/off edges with wall-clock times.
- Chat: the chat panel is kept open and new messages are scraped.
- Roster: the People panel is opened periodically to record who is present.
- Screens: the shared-screen element is grabbed every few seconds and kept
  only when it visibly changed.

All events go to events.jsonl as {"t": seconds since recording start, "type": ...}.
Teams' DOM shifts between builds: selectors are in SEL / the JS config, and the
bot saves DOM snapshots under debug/ so they can be fixed from a real meeting.
"""

import asyncio
import hashlib
import io
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageChops
from playwright.async_api import Page

from . import config

log = logging.getLogger(__name__)

# A tile's data-tid is the participant's name, unless it looks like an internal id.
ID_LIKE = re.compile(r"^[0-9a-f-]{16,}$|stream|tile|outline|video|participant|^\d+$", re.I)

# Roster section headers, e.g. "In this meeting (2)", "Invited (1)", "In the lobby (3)".
UNSETTLED_MAX_S = 30  # keep a frame at least this often while the screen never settles

ROSTER_HEADER = re.compile(r"\(\d+\)\s*$|^(in this meeting|invited|in the lobby|others|suggestions)\b", re.I)

SEL = {
    "chat_button": ['#chat-button', 'button[data-tid="calling-toolbar-chat-button"]',
                    'button[aria-label^="Chat"]', 'button[aria-label*="Show conversation"]'],
    "people_button": ['#roster-button', 'button[data-tid="calling-toolbar-people-button"]',
                      'button[aria-label^="People"]', 'button[aria-label*="Show participants"]'],
    "roster_entry": ['[data-tid="roster-participant"]', '[data-tid*="participantRosterListItem"]',
                     '[data-tid*="roster-item"]',
                     # leaf items only: group headers ("In this meeting (2)") are treeitems with children
                     '[role="tree"] [role="treeitem"]:not(:has([role="treeitem"]))'],
    # Shared content. The last entry is a heuristic: a big <video>/<canvas> on the stage.
    "screen_share": ['[data-stream-type="ScreenSharing"]', '[data-stream-type*="Screen"]',
                     '[data-tid*="screen-share"]', '[data-tid*="content-share"]',
                     '[data-tid*="contentShare"]'],
}

# In-page speaker sampler. Signals are those Teams uses for its speaking outline
# (see the open-source Vexa bot): the outline element gains class
# `vdi-frame-occlusion`, or an aria state says speaking, or its inline style animates.
SPEAKER_JS = r"""
(cfg) => {
  if (window.__ntSpk) return;
  cfg.idLike = new RegExp(cfg.idLike, 'i');
  const st = window.__ntSpk = { events: [], on: new Map(), styles: new Map() };
  const BAD = /^(unknown|you|\d+:\d+|.{0,1})$/i;
  const nameOf = (tile) => {
    const tid = tile.getAttribute('data-tid') || '';
    if (tid && !cfg.idLike.test(tid)) return tid.trim();
    for (const s of cfg.nameSel) {
      const el = tile.querySelector(s);
      const t = el && (el.getAttribute('title') || el.textContent || '').trim();
      if (t) return t;
    }
    const al = tile.getAttribute('aria-label') || '';
    return al.split(',')[0].trim();
  };
  const speaking = (tile, key, now) => {
    const o = tile.querySelector('[data-tid="voice-level-stream-outline"]');
    if (!o) return false;
    if (o.closest('.vdi-frame-occlusion') || o.querySelector('.vdi-frame-occlusion')) return true;
    const aria = [o.getAttribute('aria-label'), o.getAttribute('aria-description')].join(' ');
    if (o.getAttribute('aria-pressed') === 'true') return true;
    if (/\b(speaking|talking)\b/i.test(aria) && !/\bnot\s+(speaking|talking)\b|\bmuted\b/i.test(aria)) return true;
    // Inline style animating (voice-level pulse) counts as speaking for a short hold.
    const sig = (o.getAttribute('style') || '').replace(/\s+/g, '');
    const s = st.styles.get(key) || { sig: sig, seen: new Set([sig]), until: 0 };
    if (sig !== s.sig) { s.seen.add(sig); s.sig = sig; if (s.seen.size >= 3) s.until = now + 0.4; }
    st.styles.set(key, s);
    return now < s.until;
  };
  setInterval(() => {
    const now = Date.now() / 1000;
    const cur = new Set();
    for (const tile of document.querySelectorAll('[data-stream-type][data-tid]')) {
      const name = nameOf(tile);
      if (!name || BAD.test(name)) continue;
      if (speaking(tile, name, now)) cur.add(name);
    }
    for (const n of cur) if (!st.on.has(n)) { st.on.set(n, now); st.events.push({ ts: now, name: n, on: true }); }
    for (const n of [...st.on.keys()]) if (!cur.has(n)) { st.on.delete(n); st.events.push({ ts: now, name: n, on: false }); }
  }, cfg.pollMs);
}
"""

DRAIN_JS = "() => { const s = window.__ntSpk; if (!s) return []; const e = s.events; s.events = []; return e; }"

TILE_NAMES_JS = r"""
() => [...document.querySelectorAll('[data-stream-type][data-tid]')]
  .map(t => t.getAttribute('data-tid')).filter(Boolean)
"""

# Chat, per the live Teams DOM (Dec 2026): each entry is a [data-tid="chat-pane-item"]. In a
# user message the author name and <time> sit next to (not inside) the
# [data-tid="chat-pane-message"] body; follow-up messages from the same person omit the author,
# so it carries over from the previous one. System notices ("X was invited") use
# [data-tid="control-message-renderer"] and are skipped.
CHAT_JS = r"""
() => {
  const out = [];
  let lastAuthor = '';
  for (const item of document.querySelectorAll('[data-tid="chat-pane-item"]')) {
    if (item.querySelector('[data-tid="control-message-renderer"]')) continue;
    const msg = item.querySelector('[data-tid="chat-pane-message"]');
    if (!msg) continue;
    const author = item.querySelector('[data-tid="message-author-name"]');
    if (author && author.innerText.trim()) lastAuthor = author.innerText.trim();
    const body = msg.querySelector('[id^="content-"]') || msg.querySelector('[data-tid="messageBodyContent"]');
    const text = body ? body.innerText.trim() : '';
    if (!text) continue;
    const time = item.querySelector('time[datetime]');
    out.push({
      id: msg.getAttribute('data-mid') || '',
      sender: lastAuthor,
      time: time ? time.getAttribute('datetime') : '',
      text: text,
    });
  }
  return out;
}
"""


async def _first_visible(page: Page, sels: list[str]):
    for s in sels:
        loc = page.locator(s).first
        try:
            if await loc.is_visible():
                return loc
        except Exception:
            pass
    return None


class EventLog:
    def __init__(self, path: Path, rec_start: float):
        self.path = path
        self.rec_start = rec_start
        self._f = open(path, "a", encoding="utf-8")

    def write(self, type_: str, t: float | None = None, **data) -> None:
        t = time.time() - self.rec_start if t is None else t
        self._f.write(json.dumps({"t": round(t, 2), "type": type_, **data}) + "\n")
        self._f.flush()

    def close(self) -> None:
        self._f.close()


class Capture:
    def __init__(self, page: Page, out_dir: Path, rec_start: float):
        self.page = page
        self.out_dir = out_dir
        self.rec_start = rec_start
        self.log = EventLog(out_dir / "events.jsonl", rec_start)
        self.screens_dir = out_dir / "screens"
        self.screens_dir.mkdir(exist_ok=True)
        (out_dir / "debug").mkdir(exist_ok=True)
        self._chat_seen: set[str] = set()
        self._people_seen: set[str] = set()
        self._last_frame: Image.Image | None = None
        self._prev_sample: Image.Image | None = None
        self._unsettled_since: float | None = None
        self._frame_no = 0
        self._sharing = False
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        await self.page.evaluate(SPEAKER_JS, {
            "pollMs": config.SPEAKER_POLL_MS,
            "nameSel": ['[data-tid*="display-name"]', '[data-tid*="participant-name"]', 'span[title]'],
            "idLike": ID_LIKE.pattern,
        })
        await self._open_panel("chat_button")
        await self.dump_dom("incall_start")
        for coro in (self._speaker_loop(), self._chat_loop(), self._roster_loop(), self._screen_loop()):
            self._tasks.append(asyncio.create_task(self._guard(coro)))
        self._tasks.append(asyncio.create_task(self._guard(self._late_dump())))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        try:  # final drain so the last speaker turn isn't lost
            await self._drain_speakers()
            await self._scrape_chat()
        except Exception:
            pass
        self.log.close()

    async def dump_dom(self, name: str) -> None:
        try:
            html = await self.page.content()
            (self.out_dir / "debug" / f"dom_{name}.html").write_text(html, encoding="utf-8")
            await self.page.screenshot(path=str(self.out_dir / "debug" / f"{name}.png"))
        except Exception as e:
            log.debug("dom dump failed: %s", e)

    @staticmethod
    async def _guard(coro) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("capture task crashed")

    async def _late_dump(self) -> None:
        await asyncio.sleep(90)  # once people are talking / sharing
        await self.dump_dom("incall_90s")

    # --- speakers -----------------------------------------------------------
    async def _speaker_loop(self) -> None:
        while True:
            await asyncio.sleep(2)
            await self._drain_speakers()

    async def _drain_speakers(self) -> None:
        for e in await self.page.evaluate(DRAIN_JS):
            self.log.write("speaker", t=e["ts"] - self.rec_start, name=e["name"], on=e["on"])
            self._note_person(e["name"], "tile")

    def _note_person(self, name: str, via: str) -> None:
        name = name.strip()
        if name and name not in self._people_seen:
            self._people_seen.add(name)
            self.log.write("participant", name=name, via=via)

    # --- chat ---------------------------------------------------------------
    async def _chat_loop(self) -> None:
        while True:
            await asyncio.sleep(config.CHAT_INTERVAL_S)
            await self._scrape_chat()

    async def _scrape_chat(self) -> None:
        for m in await self.page.evaluate(CHAT_JS):
            key = m["id"] or hashlib.sha1(f"{m['sender']}|{m['time']}|{m['text']}".encode()).hexdigest()
            if key in self._chat_seen:
                continue
            self._chat_seen.add(key)
            # Prefer Teams' own send time over "when we noticed it" (up to CHAT_INTERVAL_S late).
            # Messages sent before recording get a negative t.
            t = None
            try:
                sent = datetime.fromisoformat(m["time"].replace("Z", "+00:00")).timestamp()
                if abs(sent - time.time()) < 12 * 3600:
                    t = sent - self.rec_start
            except ValueError:
                pass
            self.log.write("chat", t=t, sender=m["sender"], sent_at=m["time"], text=m["text"])
            if m["sender"]:
                self._note_person(m["sender"], "chat")

    async def _open_panel(self, key: str) -> bool:
        btn = await _first_visible(self.page, SEL[key])
        if not btn:
            return False
        try:
            if (await btn.get_attribute("aria-pressed")) != "true":
                await btn.click(timeout=3000)
            return True
        except Exception:
            return False

    # --- roster -------------------------------------------------------------
    async def _roster_loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            await self._scrape_roster()
            await asyncio.sleep(config.ROSTER_INTERVAL_S)

    async def _scrape_roster(self) -> None:
        for n in await self.page.evaluate(TILE_NAMES_JS):
            if not ID_LIKE.search(n):
                self._note_person(n, "tile")
        if not await self._open_panel("people_button"):
            return
        await asyncio.sleep(2)
        names: list[str] = []
        for sel in SEL["roster_entry"]:
            for el in await self.page.locator(sel).all():
                label = (await el.get_attribute("aria-label")) or (await el.inner_text())
                name = label.split(",")[0].split("\n")[0].strip()
                if name and not ROSTER_HEADER.search(name):
                    names.append(name)
            if names:
                break
        for n in names:
            self._note_person(n, "roster")
        if names:
            self.log.write("roster", names=sorted(set(names)))
        await self._open_panel("chat_button")  # back to chat

    # --- shared screen ------------------------------------------------------
    async def _screen_loop(self) -> None:
        while True:
            await asyncio.sleep(config.SCREEN_INTERVAL_S)
            el = await self._find_share()
            if el is None:
                if self._sharing:
                    self._sharing = False
                    self._last_frame = None
                    self.log.write("screen_share_end")
                continue
            try:
                png = await el.screenshot(type="png", timeout=5000)
            except Exception:
                continue
            img = Image.open(io.BytesIO(png)).convert("RGB")
            if not self._sharing:
                self._sharing = True
                self._prev_sample = None
                self.log.write("screen_share_start")
            self._consider(img)

    def _consider(self, img: Image.Image) -> None:
        """Keep a frame when the screen differs from the last kept frame AND has settled
        (looks the same as the previous sample), so app switches, scrolling and slide
        transitions don't produce a burst of half-drawn frames. A screen that never
        settles (video, live demo) still gets a frame every UNSETTLED_MAX_S."""
        small = self._small(img)
        prev, self._prev_sample = self._prev_sample, small
        now = time.time()
        if self._last_frame is not None and self._diff(small, self._last_frame) < config.SCREEN_CHANGE_THRESHOLD:
            self._unsettled_since = None
            return  # same as what we already kept
        settled = prev is not None and self._diff(small, prev) < config.SCREEN_CHANGE_THRESHOLD
        if self._unsettled_since is None:
            self._unsettled_since = now
        if settled or now - self._unsettled_since >= UNSETTLED_MAX_S:
            self._last_frame = small
            self._unsettled_since = None
            self._save_frame(img)

    async def _find_share(self):
        el = await _first_visible(self.page, SEL["screen_share"])
        if el:
            return el
        # Heuristic fallback: a <video>/<canvas> covering a large part of the stage.
        idx = await self.page.evaluate("""() => {
            const vw = innerWidth * innerHeight; let best = -1, area = 0;
            document.querySelectorAll('video, canvas').forEach((v, i) => {
              const r = v.getBoundingClientRect(); const a = r.width * r.height;
              if (a > area) { area = a; best = i; } });
            return area > 0.35 * vw ? best : -1; }""")
        if idx < 0:
            return None
        # Only treat it as a share if no participant tile wraps it (that'd be a webcam).
        loc = self.page.locator("video, canvas").nth(idx)
        wrapped = await loc.evaluate("v => !!v.closest('[data-stream-type][data-tid]:not([data-stream-type*=\"Screen\"])')")
        return None if wrapped else loc

    @staticmethod
    def _small(img: Image.Image) -> Image.Image:
        return img.convert("L").resize((192, 108))  # fine enough that one new line of slide text registers

    @staticmethod
    def _diff(a: Image.Image, b: Image.Image) -> float:
        """Fraction of pixels that changed. The per-pixel tolerance ignores compression shimmer."""
        d = ImageChops.difference(a, b).point(lambda p: 255 if p > 32 else 0)
        return d.histogram()[255] / (a.width * a.height)

    def _save_frame(self, img: Image.Image) -> None:
        self._frame_no += 1
        t = time.time() - self.rec_start
        hh, mm, ss = int(t // 3600), int(t % 3600 // 60), int(t % 60)
        name = f"{self._frame_no:03d}_{hh:02d}-{mm:02d}-{ss:02d}.jpg"
        img.save(self.screens_dir / name, "JPEG", quality=85)
        self.log.write("screen", file=f"screens/{name}")
