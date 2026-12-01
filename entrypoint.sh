#!/bin/sh
# Virtual screen + virtual sound card, then the API.
set -e

Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/dev/null 2>&1 &

pulseaudio -D --exit-idle-time=-1 --disallow-exit --log-target=stderr
i=0
until pactl info >/dev/null 2>&1; do
  i=$((i + 1)); [ "$i" -gt 40 ] && { echo "pulseaudio did not start" >&2; exit 1; }
  sleep 0.25
done
# Idle sinks must keep producing (silent) audio, or pauses vanish from the recording
# and every timestamp after them drifts away from the speaker/chat/screen timeline.
pactl unload-module module-suspend-on-idle 2>/dev/null || true
# A silent default device: the bot's "microphone" and anything not routed to a meeting sink.
pactl load-module module-null-sink sink_name=silence sink_properties=device.description=silence >/dev/null
pactl set-default-sink silence
pactl set-default-source silence.monitor

exec uvicorn app.main:app --host 0.0.0.0 --port 8080
