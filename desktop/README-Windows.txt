LISTEN-IN FOR WINDOWS (portable)
=================================

Records a Teams meeting you're in, on this computer, and turns it into a
transcript plus screen captures you can hand to Claude. Nothing joins the
meeting, so there's no bot in the participant list.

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
3. Press "Stop and transcribe" when the meeting ends. Processing runs in the
   background: about 5-15 minutes per hour of meeting with the default
   "small" speech model, depending on the laptop.
4. When it says Done: "Copy transcript" to paste into Claude, or "Open folder"
   and drag the .zip (or transcript.md plus the screens folder) into Claude.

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

Bot sign-in (only if you also run the Listen-In bot server)
------------------------------------------------------------
Lets the bot join meetings signed in as you instead of as a guest.
1. Settings -> enter your server address (https://...) and its API key.
2. Click "Sign in for the bot...". Microsoft Edge opens with a fresh, empty
   profile (your normal Edge profile isn't touched). Sign in to Teams there,
   MFA included. The window closes itself once you're signed in, and the
   sign-in is sent to your server.
3. The server's web page then shows "The bot joins signed in as ...".
The saved sign-in works like a password for your Teams account until
Microsoft expires it (usually weeks to months). When it expires, the bot joins
as a guest and the meeting shows a note: just sign in again. To revoke it,
press "Remove" on the server page, or sign out of all sessions from your
Microsoft account's security settings.
