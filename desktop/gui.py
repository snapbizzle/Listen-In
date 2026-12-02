"""Listen-In desktop: a small window to record the meeting you're in and turn it into a transcript."""

import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox, ttk

from app import config
from desktop import recorder as rec_mod
from desktop.process import process

log = logging.getLogger("listen-in")

WHISPER_MODELS = ["small", "medium", "large-v3", "base"]
SCREEN_MODES = {"teams": "Teams window", "screen": "Whole screen", "off": "Off"}
DEFAULTS = {"me": "Me", "whisper_model": "small", "mic": "", "speaker": "",
            "screen_mode": "teams", "screen_interval_s": 3.0,
            "server_url": "", "server_key": ""}  # the Listen-In bot server, for "Sign in for the bot"


class Settings(dict):
    def __init__(self, path: Path):
        super().__init__(DEFAULTS)
        self.path = path
        try:
            self.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        try:
            self.path.write_text(json.dumps(dict(self), indent=2), encoding="utf-8")
        except OSError:
            log.exception("could not save settings")


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:40]


def open_path(p: Path) -> None:
    if sys.platform == "win32":
        os.startfile(p)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.settings = Settings(config.DATA_DIR / "settings.json")
        self.meetings_dir = config.DATA_DIR / "meetings"
        self.meetings_dir.mkdir(parents=True, exist_ok=True)
        self.recorder: rec_mod.Recorder | None = None
        self.current: dict | None = None
        self.last_done: Path | None = None
        self.jobs: "queue.Queue[tuple[Path, dict]]" = queue.Queue()
        self.status_var = tk.StringVar(value="Ready.")

        root.title("Listen-In")
        root.minsize(420, 0)
        self._build()
        self._apply_model_setting()
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._warm_up, daemon=True).start()
        self._queue_unprocessed()
        self._tick()
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    # --- layout ---------------------------------------------------------------
    def _build(self) -> None:
        f = ttk.Frame(self.root, padding=14)
        f.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Meeting title").grid(row=0, column=0, sticky="w")
        self.title_var = tk.StringVar()
        ttk.Entry(f, textvariable=self.title_var).grid(row=0, column=1, columnspan=2, sticky="ew", pady=2)

        self.btn = ttk.Button(f, text="● Start recording", command=self.toggle)
        self.btn.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        self.clock = ttk.Label(f, text="00:00:00", font=("Segoe UI", 11, "bold"))
        self.clock.grid(row=1, column=2, padx=(10, 0))

        ttk.Label(f, text="Your mic").grid(row=2, column=0, sticky="w")
        self.mic_meter = ttk.Progressbar(f, maximum=1.0)
        self.mic_meter.grid(row=2, column=1, columnspan=2, sticky="ew", pady=2)
        ttk.Label(f, text="Meeting audio").grid(row=3, column=0, sticky="w")
        self.meet_meter = ttk.Progressbar(f, maximum=1.0)
        self.meet_meter.grid(row=3, column=1, columnspan=2, sticky="ew", pady=2)

        ttk.Label(f, text="Screen capture").grid(row=4, column=0, sticky="w", pady=(6, 0))
        self.screen_var = tk.StringVar(value=self.settings["screen_mode"])
        sf = ttk.Frame(f)
        sf.grid(row=4, column=1, columnspan=2, sticky="w", pady=(6, 0))
        for i, (k, label) in enumerate(SCREEN_MODES.items()):
            ttk.Radiobutton(sf, text=label, value=k, variable=self.screen_var,
                            command=self._save_screen_mode).grid(row=0, column=i, padx=(0, 8))

        ttk.Label(f, textvariable=self.status_var, wraplength=400, foreground="#555").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(10, 4))

        bf = ttk.Frame(f)
        bf.grid(row=6, column=0, columnspan=3, sticky="ew")
        self.copy_btn = ttk.Button(bf, text="Copy transcript", command=self.copy_transcript, state="disabled")
        self.copy_btn.pack(side="left")
        self.open_btn = ttk.Button(bf, text="Open folder", command=self.open_last, state="disabled")
        self.open_btn.pack(side="left", padx=6)
        ttk.Button(bf, text="All meetings", command=lambda: open_path(self.meetings_dir)).pack(side="left")
        ttk.Button(bf, text="Settings", command=self.open_settings).pack(side="right")

    # --- recording --------------------------------------------------------------
    def toggle(self) -> None:
        if self.recorder is None:
            self.start()
        else:
            self.stop()

    def start(self) -> None:
        title = self.title_var.get().strip() or "Teams meeting"
        started = datetime.now()
        folder = self.meetings_dir / f"{started:%Y-%m-%d_%H%M}_{_slug(title) or 'meeting'}"
        try:
            self.recorder = rec_mod.Recorder(
                folder, mic_name=self.settings["mic"], speaker_name=self.settings["speaker"],
                screen_mode=self.screen_var.get(), screen_interval_s=float(self.settings["screen_interval_s"]),
                screen_threshold=config.SCREEN_CHANGE_THRESHOLD)
            self.recorder.start()
        except Exception as e:
            log.exception("could not start recording")
            self.recorder = None
            messagebox.showerror("Listen-In", f"Couldn't start recording:\n{e}")
            return
        self.current = {"id": folder.name, "title": title, "source": "local", "url": None,
                        "bot_name": None, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        (folder / "meeting.json").write_text(json.dumps(self.current, indent=2), encoding="utf-8")
        self.btn.configure(text="■ Stop and transcribe")
        self.status_var.set("Recording. Remember to let people know they're being recorded.")

    def stop(self) -> None:
        r, meta = self.recorder, self.current
        self.recorder = self.current = None
        r.stop()
        self.btn.configure(text="● Start recording")
        self.mic_meter["value"] = self.meet_meter["value"] = 0
        self.jobs.put((r.out_dir, meta))
        self.status_var.set("Stopped. Processing in the background…")

    # --- background processing --------------------------------------------------
    def _worker(self) -> None:
        while True:
            out_dir, meta = self.jobs.get()
            say = lambda s, d=out_dir: self.root.after(0, self.status_var.set, f"{d.name}: {s}")  # noqa: E731
            try:
                process(out_dir, meta, self.settings["me"] or "Me", on_status=say)
                n = len(list((out_dir / "screens").glob("*.jpg"))) if (out_dir / "screens").exists() else 0
                say(f"Done. Transcript and {n} screen captures are in the folder (zip ready for Claude).")
                self.root.after(0, self._set_last, out_dir)
            except Exception as e:
                log.exception("processing %s failed", out_dir)
                say(f"Failed: {e}")

    def _set_last(self, d: Path) -> None:
        self.last_done = d
        self.copy_btn.configure(state="normal")
        self.open_btn.configure(state="normal")

    def _queue_unprocessed(self) -> None:
        """Recordings left unprocessed (app closed mid-way, crash): process them now."""
        for d in sorted(self.meetings_dir.iterdir()):
            if d.is_dir() and (d / "meeting.json").exists() and not (d / "transcript.md").exists():
                try:
                    self.jobs.put((d, json.loads((d / "meeting.json").read_text(encoding="utf-8"))))
                except ValueError:
                    pass

    def _warm_up(self) -> None:
        """Download/load the speech model now, so the first meeting doesn't wait for it."""
        try:
            self.root.after(0, self._status_if_idle, "Loading speech model (downloads ~0.5 GB on first run)…")
            from app import transcribe
            transcribe._get_model()
            self.root.after(0, self._status_if_idle, "Ready.")
        except Exception as e:
            log.exception("model warm-up failed")
            self.root.after(0, self._status_if_idle, f"Couldn't load the speech model yet: {e}")

    def _status_if_idle(self, s: str) -> None:
        if self.recorder is None and self.jobs.empty():
            self.status_var.set(s)

    # --- misc -------------------------------------------------------------------------
    def _tick(self) -> None:
        r = self.recorder
        if r is not None:
            secs = int(time.time() - r.t0)
            self.clock.configure(text=f"{secs // 3600:02d}:{secs % 3600 // 60:02d}:{secs % 60:02d}")
            self.mic_meter["value"] = r.mic.level
            self.meet_meter["value"] = r.meeting.level
            problems = [f"{t.label}: {t.error}" for t in (r.mic, r.meeting) if t.error]
            if r.screens.status.startswith(("Teams window", "screen capture error")):
                problems.append(r.screens.status)
            self.status_var.set("Recording. " + ("  ⚠ " + "; ".join(problems) if problems
                                                 else "Remember to let people know they're being recorded."))
        self.root.after(200, self._tick)

    def copy_transcript(self) -> None:
        if self.last_done and (self.last_done / "transcript.md").exists():
            self.root.clipboard_clear()
            self.root.clipboard_append((self.last_done / "transcript.md").read_text(encoding="utf-8"))
            self.status_var.set("Transcript copied. Paste it into Claude.")

    def open_last(self) -> None:
        if self.last_done:
            open_path(self.last_done)

    def _save_screen_mode(self) -> None:
        self.settings["screen_mode"] = self.screen_var.get()
        self.settings.save()

    def _apply_model_setting(self) -> None:
        from app import transcribe
        if config.WHISPER_MODEL != self.settings["whisper_model"]:
            config.WHISPER_MODEL = self.settings["whisper_model"]
            transcribe._model = None  # reload on next use

    def open_settings(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("Listen-In settings")
        win.transient(self.root)
        f = ttk.Frame(win, padding=14)
        f.grid(sticky="nsew")
        try:
            mics, speakers = rec_mod.list_devices()
        except Exception as e:
            mics, speakers = [], []
            log.warning("could not list audio devices: %s", e)
        me = tk.StringVar(value=self.settings["me"])
        model = tk.StringVar(value=self.settings["whisper_model"])
        mic = tk.StringVar(value=self.settings["mic"] or "(system default)")
        spk = tk.StringVar(value=self.settings["speaker"] or "(system default)")
        rows = [
            ("Your name in transcripts", ttk.Entry(f, textvariable=me, width=36)),
            ("Speech model", ttk.Combobox(f, textvariable=model, values=WHISPER_MODELS, state="readonly")),
            ("Your microphone", ttk.Combobox(f, textvariable=mic, values=["(system default)", *mics], state="readonly", width=34)),
            ("Meeting audio plays on", ttk.Combobox(f, textvariable=spk, values=["(system default)", *speakers], state="readonly", width=34)),
        ]
        for i, (label, w) in enumerate(rows):
            ttk.Label(f, text=label).grid(row=i, column=0, sticky="w", pady=3, padx=(0, 10))
            w.grid(row=i, column=1, sticky="ew", pady=3)
        ttk.Label(f, foreground="#555", wraplength=380, text=(
            "“Meeting audio plays on” must be the device Teams plays through (your headset or speakers). "
            "“small” is fast on most laptops; “medium” and “large-v3” are more accurate but much slower."
        )).grid(row=len(rows), column=0, columnspan=2, sticky="w", pady=(8, 0))

        # --- the bot server (optional) ---
        r0 = len(rows) + 1
        ttk.Separator(f).grid(row=r0, column=0, columnspan=2, sticky="ew", pady=12)
        ttk.Label(f, text="Bot server (optional)", font=("Segoe UI", 10, "bold")).grid(
            row=r0 + 1, column=0, columnspan=2, sticky="w")
        server = tk.StringVar(value=self.settings["server_url"])
        key = tk.StringVar(value=self.settings["server_key"])
        ttk.Label(f, text="Server address").grid(row=r0 + 2, column=0, sticky="w", pady=3)
        ttk.Entry(f, textvariable=server, width=36).grid(row=r0 + 2, column=1, sticky="ew", pady=3)
        ttk.Label(f, text="API key").grid(row=r0 + 3, column=0, sticky="w", pady=3)
        ttk.Entry(f, textvariable=key, show="•", width=36).grid(row=r0 + 3, column=1, sticky="ew", pady=3)
        ttk.Button(f, text="Sign in for the bot…", command=lambda: self.bot_sign_in(
            win, server.get().strip(), key.get().strip())).grid(row=r0 + 4, column=1, sticky="w", pady=(6, 0))
        ttk.Label(f, foreground="#555", wraplength=380, text=(
            "Lets the bot join meetings signed in as you. Opens Edge with a fresh profile; you sign in to "
            "Teams there and the session is sent to the server. It works like a password, so only use a "
            "server you control (https://)."
        )).grid(row=r0 + 5, column=0, columnspan=2, sticky="w", pady=(6, 0))
        rows_end = r0 + 6

        def save():
            self.settings.update({
                "me": me.get().strip() or "Me", "whisper_model": model.get(),
                "mic": "" if mic.get().startswith("(") else mic.get(),
                "speaker": "" if spk.get().startswith("(") else spk.get(),
                "server_url": server.get().strip(), "server_key": key.get().strip(),
            })
            self.settings.save()
            self._apply_model_setting()
            win.destroy()

        ttk.Button(f, text="Save", command=save).grid(row=rows_end, column=1, sticky="e", pady=(12, 0))

    def bot_sign_in(self, parent, server: str, key: str) -> None:
        """Run the sign-in in a background thread with a small progress dialog."""
        import asyncio
        from desktop import bot_signin
        if server:
            self.settings.update({"server_url": server, "server_key": key})
            self.settings.save()
        dlg = tk.Toplevel(parent)
        dlg.title("Sign in for the bot")
        dlg.transient(parent)
        f = ttk.Frame(dlg, padding=14)
        f.grid()
        msg = tk.StringVar(value="Opening a browser…")
        ttk.Label(f, textvariable=msg, wraplength=360).grid(row=0, column=0, columnspan=2, sticky="w")
        done, cancel = threading.Event(), threading.Event()
        btn_done = ttk.Button(f, text="I'm signed in", command=done.set)
        btn_done.grid(row=1, column=0, sticky="w", pady=(10, 0))
        btn_cancel = ttk.Button(f, text="Cancel", command=lambda: (cancel.set(), dlg.destroy()))
        btn_cancel.grid(row=1, column=1, sticky="e", pady=(10, 0))
        say = lambda s: self.root.after(0, msg.set, s)  # noqa: E731

        def finish(text: str) -> None:
            if dlg.winfo_exists():
                msg.set(text)
                btn_done.grid_remove()
                btn_cancel.configure(text="Close", command=dlg.destroy)

        def work():
            try:
                state = asyncio.run(bot_signin.sign_in(on_status=say, done=done, cancel=cancel))
                who = (bot_signin.teams_session.account(state) or {}).get("username", "your account")
                if server:
                    say("Sending the sign-in to your server…")
                    info = bot_signin.upload(state, server, key)
                    acct = (info.get("account") or {}).get("username", who)
                    text = f"Done. The bot will join meetings signed in as {acct}."
                else:
                    dest = bot_signin.save_locally(state, config.DATA_DIR / "bot-sign-in.json")
                    text = (f"Signed in as {who}. No server address is set, so the sign-in was saved to "
                            f"{dest}. Upload it on the server's web page (Bot sign-in), then delete this "
                            "file: it works like a password.")
                self.root.after(0, finish, text)
            except bot_signin.Cancelled:
                self.root.after(0, finish, "Cancelled. Nothing was saved.")
            except Exception as e:
                log.exception("bot sign-in failed")
                self.root.after(0, finish, f"Sign-in failed: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_close(self) -> None:
        if self.recorder is not None:
            if not messagebox.askyesno("Listen-In", "Stop recording and quit? "
                                       "The recording will be transcribed next time you open Listen-In."):
                return
            self.recorder.stop()
        self.root.destroy()


def run() -> None:
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
