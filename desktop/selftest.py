"""`Listen-In.exe --selftest`: checks the packaged app end to end, without a meeting.

Used by the Windows build to catch missing files in the frozen bundle. Writes a report
to <data>/selftest.txt and exits non-zero on failure. If LISTEN_IN_SELFTEST_WAV points
to a speech recording, it is run through the full pipeline as the "meeting" track.
"""

import json
import os
import shutil
import subprocess
import time
import traceback
from pathlib import Path


def selftest(data: Path) -> int:
    lines: list[str] = []
    ok = True

    def check(name, fn):
        nonlocal ok
        t = time.time()
        try:
            detail = fn()
            lines.append(f"PASS {name} ({time.time() - t:.1f}s) {detail or ''}")
        except Exception:
            ok = False
            lines.append(f"FAIL {name}\n{traceback.format_exc()}")

    def imports():
        import ctranslate2, faster_whisper, mss, numpy, PIL, sherpa_onnx, soundcard, tkinter  # noqa: F401, E401
        return f"ctranslate2 {ctranslate2.__version__}, sherpa-onnx {sherpa_onnx.__version__}"

    def audio_devices():
        try:
            from desktop.recorder import list_devices
            mics, spks = list_devices()
            return f"{len(mics)} mics, {len(spks)} speakers"
        except Exception as e:  # build machines often have no audio hardware
            return f"(no audio devices here: {e})"

    def screen():
        import mss
        with mss.MSS() as s:
            shot = s.grab(s.monitors[1])
        return f"{shot.size}"

    def window():
        import tkinter as tk
        root = tk.Tk()
        root.update()
        root.destroy()

    def pipeline():
        import numpy as np
        from app import config
        from desktop.process import process
        wav = os.environ.get("LISTEN_IN_SELFTEST_WAV")
        if not wav:
            return "(skipped: LISTEN_IN_SELFTEST_WAV not set)"
        d = data / "meetings" / "selftest"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-i", wav, "-ac", "1", "-ar", "16000",
                            "-f", "s16le", str(d / "meeting.pcm")], check=True)
        else:  # plain 16-bit PCM WAV
            import wave
            with wave.open(wav) as w:
                assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2
                (d / "meeting.pcm").write_bytes(w.readframes(w.getnframes()))
        n = (d / "meeting.pcm").stat().st_size // 2
        (d / "mic.pcm").write_bytes(np.zeros(n, np.int16).tobytes())
        (d / "events.jsonl").write_text("")
        meta = {"id": "selftest", "title": "Self-test", "source": "local", "started_at": None}
        process(d, meta, "Me")
        text = (d / "transcript.json").read_text(encoding="utf-8")
        utts = json.loads(text)["utterances"]
        assert utts, "no speech recognized"
        return f"model={config.WHISPER_MODEL}: " + " | ".join(f"{u['speaker']}: {u['text']}" for u in utts)[:300]

    def browser():
        """The sign-in helper drives the installed Edge/Chrome through Playwright's bundled driver."""
        import asyncio
        from playwright.async_api import async_playwright
        from desktop.bot_signin import _launch

        async def go():
            async with async_playwright() as pw:
                b = await _launch(pw)
                page = await b.new_page()
                await page.set_content("<title>ok</title>")
                title = await page.title()
                version = b.version
                await b.close()
                return f"{version}, page title {title!r}"
        return asyncio.run(go())

    check("imports", imports)
    check("audio devices", audio_devices)
    check("screen grab", screen)
    check("window", window)
    check("browser for bot sign-in", browser)
    check("transcribe + diarize + assemble", pipeline)

    report = "\n".join(lines) + f"\n{'OK' if ok else 'FAILED'}\n"
    (data / "selftest.txt").write_text(report, encoding="utf-8")
    print(report)
    return 0 if ok else 1
