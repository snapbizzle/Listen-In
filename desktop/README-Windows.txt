LISTEN-IN FOR WINDOWS (portable)
=================================

Records a Teams meeting you're in, on this computer, and turns it into a
transcript plus screen captures you can hand to Claude. Nothing joins the
meeting: it only runs when you press Start.

Getting started
---------------
1. Unzip this folder anywhere you can write to (Documents, Desktop, a USB stick).
   Don't put it in Program Files.
2. Run Listen-In.exe. Windows SmartScreen may warn about an unrecognized app:
   choose "More info" -> "Run anyway" (the app isn't code-signed).
3. First run only: it downloads the speech model (~0.5 GB) and two small voice
   models (~33 MB). Wait until the status line says "Ready."
4. Open Settings once: enter your name, and check that "Meeting audio plays on"
   is the device Teams plays through (headset or speakers).

Recording a meeting
-------------------
1. Type a title, press "Start recording". Let people know they're being recorded.
2. Check both meters move: "Your mic" when you talk, "Meeting audio" when others do.
3. Type notes in "My notes" whenever you like (shortcuts below).
4. Press "Stop recording" when the meeting ends. The transcript is made in the
   background: about 5-15 minutes per hour of meeting with the default
   "small" speech model, depending on the laptop. Meanwhile, add any last
   notes, then press "Close meeting".
5. When it says the transcript is ready: "Copy transcript" to paste into
   Claude, or "Open folder" and drag the .zip into Claude.

Notes shortcuts (at the start of a line)
----------------------------------------
  - or * then space   bullet (Enter continues; Enter on an empty bullet ends it)
  Tab / Shift+Tab     nest / un-nest a list line
  1. then space       numbered list that keeps counting
  [] then space       to-do box; click the box to tick it
  # then space        heading
  Backspace right after a bullet turns it back into plain text.
Your notes go at the top of the transcript, under "My notes".

Sound quality and echo
----------------------
"Meeting audio" is recorded digitally, before it reaches your speakers, so
cheap laptop speakers don't affect it. On laptop speakers your microphone
also picks up the meeting (echo); after the meeting Listen-In lines the two
recordings up and keeps your microphone only while you're the one talking,
so the echo doesn't end up in the transcript. A headset or earbuds still
give the cleanest result. Keep Teams' own volume at a normal level.

Screen capture
--------------
"Teams window": snapshots the Teams window every 3 seconds and keeps one
image each time the view settles on something new (a slide, a shared screen).
It pauses while Teams is minimized, so it never captures your other windows.
"Whole screen" captures your main monitor instead. "Off" disables it.

Where things are
----------------
Everything lives in the "Listen-In data" folder next to Listen-In.exe:
  meetings\<date>_<title>\   transcript.md, transcript.json, screens\, the zip,
                             and the raw audio (mic.pcm, meeting.pcm)
  models\                    downloaded speech/voice models
  listen-in.log              send this along if something goes wrong
If you close the app mid-recording, the recording is transcribed next time.
