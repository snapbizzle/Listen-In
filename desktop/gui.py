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

from core import config
from desktop import recorder as rec_mod
from desktop.notes import NotesEditor
from desktop.process import finalize, process

log = logging.getLogger("listen-in")

WHISPER_MODELS = ["small", "medium", "large-v3", "base"]
SCREEN_MODES = {"teams": "Teams window", "screen": "Whole screen", "off": "Off"}
DEFAULTS = {"me": "Me", "whisper_model": "small", "mic": "", "speaker": "",
            "screen_mode": "teams", "screen_interval_s": 3.0}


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
        self.meeting_dir: Path | None = None   # open meeting (recording, or stopped but not closed)
        self._save_after: str | None = None
        self.last_done: Path | None = None
        self.jobs: "queue.Queue[tuple[str, Path, dict | None]]" = queue.Queue()
        self.status_var = tk.StringVar(value="Ready.")

        root.title(f"Listen-In {config.VERSION}")
        root.minsize(460, 480)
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
        self.root.rowconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(6, weight=1)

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

        nh = ttk.Frame(f)
        nh.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(12, 2))
        ttk.Label(nh, text="My notes", font=("Segoe UI", 10, "bold")).pack(side="left")
        ttk.Label(nh, foreground="#777", text="   - bullet   1. list   [] to-do   # heading   Tab indent").pack(side="left")
        self.notes = NotesEditor(f, on_change=self._notes_changed, height=9)
        self.notes.grid(row=6, column=0, columnspan=3, sticky="nsew")
        self.notes.set_enabled(False)

        ttk.Label(f, textvariable=self.status_var, wraplength=440, foreground="#555").grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(10, 4))

        bf = ttk.Frame(f)
        bf.grid(row=8, column=0, columnspan=3, sticky="ew")
        self.copy_btn = ttk.Button(bf, text="Copy transcript", command=self.copy_transcript, state="disabled")
        self.copy_btn.pack(side="left")
        self.open_btn = ttk.Button(bf, text="Open folder", command=self.open_last, state="disabled")
        self.open_btn.pack(side="left", padx=6)
        ttk.Button(bf, text="All meetings", command=lambda: open_path(self.meetings_dir)).pack(side="left")
        ttk.Button(bf, text="Settings", command=self.open_settings).pack(side="right")

    # --- recording --------------------------------------------------------------
    def toggle(self) -> None:
        if self.recorder is not None:
            self.stop()
        elif self.meeting_dir is not None:
            self.close_meeting()
        else:
            self.start()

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
        self.current = {"id": folder.name, "title": title,
                        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        (folder / "meeting.json").write_text(json.dumps(self.current, indent=2), encoding="utf-8")
        self.meeting_dir = folder
        self.notes.set_markdown("")
        self.notes.set_enabled(True)
        self.notes.focus()
        self.btn.configure(text="■ Stop recording")
        self.status_var.set("Recording. Remember to let people know they're being recorded.")

    def stop(self) -> None:
        r, meta = self.recorder, self.current
        self.recorder = self.current = None
        r.stop()
        self._save_notes()
        self.btn.configure(text="✓ Close meeting")
        self.mic_meter["value"] = self.meet_meter["value"] = 0
        self.jobs.put(("process", r.out_dir, meta))
        self.status_var.set("Stopped. Transcribing in the background. Add any last notes, then Close meeting.")

    def close_meeting(self) -> None:
        """Save the final notes and fold them into the transcript."""
        d = self.meeting_dir
        self._save_notes()
        self.meeting_dir = None
        self.notes.set_markdown("")
        self.notes.set_enabled(False)
        self.title_var.set("")
        self.clock.configure(text="00:00:00")
        self.btn.configure(text="● Start recording")
        self.jobs.put(("finalize", d, None))

    # --- notes autosave -------------------------------------------------------------
    def _notes_changed(self) -> None:
        if self.meeting_dir is None:
            return
        if self._save_after:
            self.root.after_cancel(self._save_after)
        self._save_after = self.root.after(800, self._save_notes)

    def _save_notes(self) -> None:
        if self._save_after:
            self.root.after_cancel(self._save_after)
            self._save_after = None
        if self.meeting_dir is None:
            return
        try:
            (self.meeting_dir / "notes.md").write_text(self.notes.get_markdown(), encoding="utf-8")
        except OSError:
            log.exception("could not save notes")

    # --- background processing --------------------------------------------------
    def _worker(self) -> None:
        while True:
            kind, out_dir, meta = self.jobs.get()
            say = lambda s, d=out_dir: self.root.after(0, self.status_var.set, f"{d.name}: {s}")  # noqa: E731
            try:
                if kind == "process":
                    process(out_dir, meta, self.settings["me"] or "Me", on_status=say)
                elif (out_dir / "words.json").exists():  # "finalize": include the latest notes
                    finalize(out_dir)
                else:
                    continue  # processing failed earlier; nothing to rebuild
                n = len(list((out_dir / "screens").glob("*.jpg"))) if (out_dir / "screens").exists() else 0
                still_open = out_dir == self.meeting_dir
                say(f"Transcript ready ({n} screen captures)." + (
                    " Add any last notes, then Close meeting." if still_open else " Zip ready for Claude."))
                self.root.after(0, self._set_last, out_dir)
            except Exception as e:
                log.exception("%s %s failed", kind, out_dir)
                say(f"Failed: {e}")

    def _set_last(self, d: Path) -> None:
        self.last_done = d
        self.copy_btn.configure(state="normal")
        self.open_btn.configure(state="normal")

    def _queue_unprocessed(self) -> None:
        """Recordings left unprocessed (app closed mid-way, crash): process them now."""
        for d in sorted(self.meetings_dir.iterdir()):
            if not (d.is_dir() and (d / "meeting.json").exists()):
                continue
            if not (d / "transcript.md").exists():
                try:
                    self.jobs.put(("process", d, json.loads((d / "meeting.json").read_text(encoding="utf-8"))))
                except ValueError:
                    pass
            elif (d / "notes.md").exists() and (d / "words.json").exists() and \
                    (d / "notes.md").stat().st_mtime > (d / "transcript.md").stat().st_mtime:
                self.jobs.put(("finalize", d, None))  # notes edited after the last build

    def _warm_up(self) -> None:
        """Download/load the speech model now, so the first meeting doesn't wait for it."""
        try:
            self.root.after(0, self._status_if_idle, "Loading speech models (downloads ~0.5 GB on first run)…")
            from core import diarize, transcribe
            transcribe._get_model()
            diarize.warm_up()
            self.root.after(0, self._status_if_idle, "Ready.")
        except Exception as e:
            log.exception("model warm-up failed")
            self.root.after(0, self._status_if_idle, f"Couldn't load the speech model yet: {e}")

    def _status_if_idle(self, s: str) -> None:
        if self.recorder is None and self.meeting_dir is None and self.jobs.empty():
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
        from core import transcribe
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

        def save():
            self.settings.update({
                "me": me.get().strip() or "Me", "whisper_model": model.get(),
                "mic": "" if mic.get().startswith("(") else mic.get(),
                "speaker": "" if spk.get().startswith("(") else spk.get(),
            })
            self.settings.save()
            self._apply_model_setting()
            win.destroy()

        ttk.Button(f, text="Save", command=save).grid(row=len(rows) + 1, column=1, sticky="e", pady=(12, 0))

    def _on_close(self) -> None:
        if self.recorder is not None:
            if not messagebox.askyesno("Listen-In", "Stop recording and quit? "
                                       "The recording will be transcribed next time you open Listen-In."):
                return
            self.recorder.stop()
        self._save_notes()
        self.root.destroy()


def run() -> None:
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
