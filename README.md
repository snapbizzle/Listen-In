# Listen-In

A portable Windows app that records the Microsoft Teams meeting you're in, on your own
laptop, and turns it into a clean, speaker-labeled transcript with screen captures, ready
to drop into Claude (or anything else) to summarize.

Nothing joins the meeting: no bot, no server, no account. Press **Start recording** when the
meeting starts, type notes as you go if you like, press **Stop recording** when it ends, add any
last notes, then **Close meeting**.

## What you get per meeting

```
Listen-In data/meetings/2026-12-02_1400_Weekly-sync/
├── 2026-12-02_1400_Weekly-sync.zip   ← drag this (or the files below) into Claude
├── transcript.md
├── transcript.json
├── notes.md                          ← what you typed in the notes box
└── screens/
    ├── 001_00-12-30.jpg
    └── 002_00-14-05.jpg
```

`transcript.md` looks like this:

```markdown
# Weekly sync

| | |
|---|---|
| Date | 2026-12-02 14:00 UTC |
| Duration | 47m 12s |
| Speaker labels | `Bryce` = speech on this computer's microphone; other voices grouped by voice clustering as Speaker 1, 2, … |
| Screen captures | 2 (in `screens/`) |

> **About this transcript.** It was generated automatically. … (tells Claude how to read it)

## My notes

### Budget
- Q3 roughly 100k over plan, mostly the conference booth
- [ ] Bob: breakdown by Friday

## Speakers
- **Bryce**: spoke 16m 2s
- **Speaker 1**: spoke 21m 40s
- **Speaker 2**: spoke 4m 3s

## Transcript

**[00:00:00] Bryce:** Good morning, everyone. Let's review the quarterly budget…

**[00:00:09] Speaker 1:** Thanks. The overage was mostly the conference booth…

*[00:12:30] [SCREEN] Screen changed: see `screens/001_00-12-30.jpg`*
```

## Get it

Download **Listen-In-windows.zip** from the
[latest build](https://github.com/snapbizzle/Listen-In/releases/tag/desktop-latest), unzip it
somewhere you can write to (Documents, Desktop), and run `Listen-In.exe`. `README.txt` inside the
folder covers first-run setup. Windows may warn that the app is unrecognized (it isn't
code-signed): **More info → Run anyway**.

## How it works

1. **Two audio tracks.**
   - *Meeting audio*: the digital sound Windows sends to your speakers or headset, captured
     before it reaches them, so your speakers' quality and the room don't matter.
   - *Your microphone.*
2. **Screen captures.** Every 3 seconds it snapshots the Teams window (or the whole screen) and
   keeps a frame only when the view has changed and settled: one image per slide, not a burst
   of half-drawn frames. It pauses while Teams is minimized.
3. **Echo handling.** On laptop speakers your microphone also hears the meeting. After the
   meeting, Listen-In
   - measures the delay between the two tracks from that echo
     ([GCC-PHAT](https://en.wikipedia.org/wiki/Generalized_cross-correlation)) and lines them up;
   - learns how loud the echo is, and keeps the microphone only where it's clearly louder than
     that (you talking). The others' voices come only from the clean digital track;
   - brings both sides to a similar volume before transcription.
   A headset avoids echo entirely; the same step then just removes background noise.
4. **Transcribe** with [faster-whisper](https://github.com/SYSTRAN/faster-whisper), locally.
5. **Who said what.** Words spoken while the microphone was "open" are yours (by the name you
   set). Everyone else is grouped by voice with [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)
   as Speaker 1, 2…, since their names aren't available locally.
6. **Assemble** your notes, speech and screen changes into one transcript, plus a zip for Claude.

## The notes box

Opens when you start a meeting and stays open after you stop recording, until you click
**Close meeting**, so you can jot things down during the call and add more right after. It saves
as you type. Shortcuts at the start of a line:

| Type | You get |
|---|---|
| `- ` or `* ` | a bullet (Enter continues the list; Enter on an empty bullet ends it) |
| Tab / Shift+Tab on a list line | nest / un-nest it |
| `1. ` | a numbered list that keeps counting |
| `[] ` | a to-do box; click it to tick it |
| `# ` | a heading |
| Backspace right after a bullet | back to plain text |

Each line you type becomes its own paragraph in the transcript, and lists stay together.

Everything runs on the laptop. The only network use is downloading the speech and voice models
on first run (about 0.5 GB).

## Things to know

- **Tell people you're recording.** Recording laws vary, and many require everyone's consent.
- Processing takes about 5–15 minutes per hour of meeting with the default *small* speech
  model, depending on the laptop; it runs in the background.
- Whisper can mishear names and jargon, and speaker grouping can slip when people talk over
  each other. The transcript header says so, which tells Claude to treat names with some caution.
- Chat messages aren't captured.

## Development

Python 3.12 on Windows:

```bash
pip install -r desktop/requirements.txt pytest
python -m pytest tests
python desktop/main.py              # the app
python desktop/main.py --selftest   # checks every component, writes Listen-In data/selftest.txt
pyinstaller desktop/listen_in.spec  # builds dist/Listen-In/ (CI does this on every push)
```

Layout: `core/` (transcription, voice clustering, transcript assembly, screen-frame keeping) and
`desktop/` (recorder, echo handling, window, packaging). The GitHub Actions workflow builds the
app on Windows, runs the packaged app's self-test on Windows text-to-speech audio, and uploads
the zip.

The older bot/server version (a bot that joins meetings by itself) is kept on the `legacy-bot` branch.
