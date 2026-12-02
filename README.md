# Listen-In

Turns Microsoft Teams meetings into a clean, speaker-labeled dataset (transcript, chat,
screen captures) you can drop into Claude (or anything else) to summarize.

It's a stripped-down take on [Vexa](https://github.com/Vexa-ai/vexa): one platform (Teams),
no GPU, no multi-tenant setup, and no AI summary. It just produces good input.

## Two ways to use it

| | **Desktop app** (Windows, portable) | **Bot** (server, Docker) |
|---|---|---|
| How | Records the meeting on the laptop you're attending from | A bot joins the meeting as a guest |
| In the participant list | Nothing extra | "Listen-In" (Teams labels it an unverified bot unless your admin allows bots) |
| You need to attend | Yes | No |
| Speaker names | You by name; others as Speaker 1, 2… | Everyone by name (from Teams' speaking indicator) |
| Chat | Not captured | Captured |
| Screen captures | Teams window or whole screen | The shared screen |

**Desktop app:** download `Listen-In-windows.zip` from the
[latest build](https://github.com/snapbizzle/Listen-In/releases/tag/desktop-latest), unzip, run
`Listen-In.exe`. `README.txt` inside covers the rest. Source: [`desktop/`](desktop/).
It captures your microphone and the meeting audio as separate tracks: words louder on your mic
are yours, and the rest are grouped by voice. The rest of this README is about the bot.

## What you get per meeting

```
2026-12-01_budget-review/
├── transcript.md     ← give this (plus screens/) to Claude
├── transcript.json   ← same data, structured
└── screens/
    ├── 001_00-12-30.jpg
    └── 002_00-14-05.jpg
```

`transcript.md` looks like this:

```markdown
# Budget review

| | |
|---|---|
| Date | 2026-12-01 14:00 UTC |
| Duration | 47m 12s |
| Speaker labels | voice clustering (pyannote), names matched from the Teams speaking indicator |
| Chat messages | 4 |
| Screen captures | 2 (in `screens/`) |

> **About this transcript.** It was generated automatically. … (explains the markers to Claude)

## Participants
- **Alice Johnson**: spoke 16m 2s
- **Bob Smith**: spoke 9m 40s
- **Carol Diaz**: did not speak (or not identified)

## Transcript

> **[before recording] [CHAT] Carol Diaz:** Agenda: https://example.com/agenda

**[00:00:00] Alice Johnson:** Good morning, everyone. Let's review the quarterly budget…

**[00:00:09] Bob Smith:** Thanks, Alice. The overage was mostly the conference booth…

*[00:12:30] [SCREEN] Screen sharing started*

*[00:12:30] [SCREEN] Shared screen changed: see `screens/001_00-12-30.jpg`*

> **[00:13:02] [CHAT] Carol Diaz:** I can help Bob with the breakdown.
```

**Handing it to Claude:** click **Download zip**, unzip it, and drag `transcript.md` plus the
images into a Claude.ai chat (or a Project). Or click **Copy transcript** and paste it if you
don't need the screenshots.

## How it works

1. **Join.** Headless-in-a-virtual-display Chromium (Playwright) opens the meeting link, picks
   "continue in browser", joins as an anonymous guest with camera and mic off, and waits in the lobby.
2. **Record.** Meeting audio is routed to a private PulseAudio sink and recorded by ffmpeg
   (16 kHz mono). The file grows in real time and is the master clock for everything else.
3. **Observe.** While recording, the bot:
   - samples the participant tiles every 250 ms for Teams' "speaking" outline and logs who is talking;
   - keeps the chat panel open and records each message (sender, Teams' own send time, text);
   - opens the People panel every 2 min to record the roster;
   - grabs the shared-screen area every 3 s and keeps a frame only when it visibly changed.
4. **Leave** when the meeting ends, you press Stop, it has been silent for 10 min, or after 4 h.
5. **Transcribe** with [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (local, CPU) with word timestamps.
6. **Diarize.** Voices are clustered: by [pyannote](https://github.com/pyannote/pyannote-audio)
   if `HF_TOKEN` is set, otherwise by [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (small,
   no token; its models download automatically). Each cluster is mapped to the Teams name whose
   "speaking" indicator overlaps it most, and each word gets the speaker of the voice under it. So
   names come from Teams, and their boundaries come from the actual voices. Voices that never lit
   a tile show as `Speaker N`.
7. **Assemble** speech, chat and screen changes into one timeline.

## Setup (VPS)

Recommended: 4 vCPU / 8 GB RAM (Whisper `small` + pyannote on CPU take roughly
0.5-1x the meeting length to process). Needs Docker with Compose.

```bash
git clone https://github.com/snapbizzle/Listen-In.git && cd Listen-In
cp .env.example .env
# edit .env: set API_KEY (openssl rand -hex 24); HF_TOKEN is optional (see below)
docker compose up -d --build
```

**Hugging Face token (optional).** Voice clustering works without one, using sherpa-onnx.
To use pyannote instead, create a read token at https://huggingface.co/settings/tokens,
accept the model terms at https://huggingface.co/pyannote/speaker-diarization-community-1, and
set `HF_TOKEN`. If you won't use pyannote, build with
`docker compose build --build-arg DIARIZATION=0` for an image about 1.5 GB smaller.

**Reaching it remotely.** The port binds to `127.0.0.1:8080`. Put a TLS reverse proxy in front;
with [Caddy](https://caddyserver.com) that's one line in a `Caddyfile`:

```
notes.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

## Using it

Open the web page, enter your API key once, paste a Teams link, and press **Send bot**.
Optionally give it a title and a time to join (leave empty to join now). Admit the bot from the
lobby when it shows up as a guest. When the meeting ends, the status goes
*recording → transcribing → diarizing → done* and the download buttons appear.

You can also **upload a recording** (any audio or video file) to get a transcript. It gets voice
clustering but no names, chat or screens.

### Joining signed in as you

By default the bot joins as an anonymous guest. To have it join signed in with your Teams
account (no name prompt, and as an org member it can skip the lobby where your settings allow):

1. In the desktop app: **Settings** → enter this server's address and API key → **Sign in for the
   bot…**. Edge opens with a fresh profile; sign in to Teams normally (MFA included).
2. The session is uploaded to `PUT /bot/session` and stored in `data/secrets/` (mode 600, never
   served back). The web page shows which account the bot uses, with a **Remove** button.
3. New meetings join signed in unless you tick **Join as a guest**. After each meeting the bot
   saves Teams' refreshed tokens, which keeps the sign-in alive longer. If it has expired, the bot
   joins as a guest and the meeting shows a note to sign in again.

The session works like a password for your account: only upload it to a server you control,
over HTTPS. Signing in doesn't hide that the bot is automated. If Teams' bot detection flags it,
the lobby label still applies (see *Things to know* below).

### API

All requests need the `X-API-Key` header (or a `?key=` query parameter).

| Method & path | What it does |
|---|---|
| `POST /meetings` `{"url", "title"?, "bot_name"?, "join_at"?, "as_guest"?}` | Send the bot (`join_at`: ISO 8601 with timezone) |
| `POST /meetings/upload` (multipart `file`, `title`) | Transcribe an existing recording |
| `GET /meetings` · `GET /meetings/{id}` | List / status |
| `POST /meetings/{id}/stop` | Make the bot leave now (or cancel a scheduled join) |
| `POST /meetings/{id}/reprocess` | Re-run transcription and diarization (e.g. after changing the model or adding `HF_TOKEN`) |
| `GET /meetings/{id}/transcript.md` · `transcript.json` · `bundle.zip` | Results |
| `GET /meetings/{id}/files/screens/…` · `files/debug/…` | Screenshots and debug captures |
| `DELETE /meetings/{id}` | Delete the meeting and all its files |
| `GET` · `PUT` · `DELETE /bot/session` | The bot's saved Teams sign-in: status / upload (JSON) / remove |

```bash
curl -H "X-API-Key: $KEY" -H 'content-type: application/json' \
  -d '{"url":"https://teams.microsoft.com/l/meetup-join/...","title":"Weekly sync"}' \
  https://notes.example.com/meetings
```

## Configuration

See `.env.example`. The useful knobs:

| Variable | Default | |
|---|---|---|
| `WHISPER_MODEL` | `small` | `medium` / `large-v3` are more accurate and several times slower on CPU |
| `WHISPER_LANGUAGE` | auto | Set (e.g. `en`) if all your meetings use one language |
| `SCREEN_CHANGE_THRESHOLD` | `0.01` | Fraction of the shared screen that must change to keep a new frame. Raise it if you get too many near-duplicate frames (e.g. someone sharing video) |
| `SPEAKER_UI_LAG_S` | `0.4` | How far the Teams speaking indicator trails the audio |
| `SILENCE_TIMEOUT_S` / `MAX_MEETING_S` / `LOBBY_TIMEOUT_S` | 600 / 14400 / 900 | When the bot gives up |

## When something breaks

Teams changes its page markup every few months. When it does, joining, speaker names, chat or
screen capture can quietly stop working. Each meeting saves what the bot saw:

- `data/meetings/<id>/debug/*.png`: screenshots at pre-join, in-call, the end, and any failure.
- `data/meetings/<id>/debug/dom_incall_*.html`: the full page markup in the call (at join and after 90 s).
- `data/meetings/<id>/events.jsonl`: every speaker, chat, roster and screen event with its time.

All selectors are in two tables: `SELECTORS` in `app/teams_bot.py` (join flow) and `SEL` /
`SPEAKER_JS` in `app/capture.py` (speakers, chat, roster, screen share). Fix them there and
**reprocess** the meeting if the audio is fine.

Things to know:

- **Your org's Teams policies decide whether a bot can join.** Unless signed in, it joins as an
  anonymous guest. If the organizer's tenant blocks anonymous join, it can't get in, and some tenants
  hide chat from guests.
- **Teams flags external bots.** Detected bots wait in the lobby, labeled as an unverified bot, and
  the organizer must confirm admitting them, whatever the lobby settings. For meetings you organize,
  an admin can turn this off for you: Teams admin center → Meetings → Meeting policies →
  *Manage external bots and their access to meetings* → **Do not detect bots**
  ([Microsoft's docs](https://learn.microsoft.com/microsoftteams/manage-external-bots)).
  If you attend the meeting yourself, the desktop app avoids the question entirely.
- **Tell people they're being recorded.** The bot shows up as a guest named "Notetaker"
  (change it with `BOT_NAME`). Recording laws vary, and many require everyone's consent.
- Speaker labels can be wrong during crosstalk, and Whisper mishears names and jargon. The
  transcript header says so, which tells Claude to treat names with some caution.
- Chat is only captured if guests can see the meeting chat.

## Development

```bash
pip install -r requirements.txt pytest
python -m pytest tests
```

Running the bot outside Docker needs `Xvfb`, PulseAudio and ffmpeg (see `entrypoint.sh` for the
setup). Set `CHROMIUM_PATH` to use a system Chromium instead of Playwright's.

Desktop app from source (Windows, Python 3.12):

```bash
pip install -r desktop/requirements.txt
python desktop/main.py              # the app
python desktop/main.py --selftest   # checks every component, writes Listen-In data/selftest.txt
pyinstaller desktop/listen_in.spec  # builds dist/Listen-In/ (CI does this on every push)
```
