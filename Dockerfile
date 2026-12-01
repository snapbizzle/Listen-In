FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg pulseaudio pulseaudio-utils xvfb tini libatomic1 \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && playwright install --with-deps chromium

# Voice clustering (pyannote). CPU torch first so pip doesn't pull the multi-GB CUDA build.
# Build with --build-arg DIARIZATION=0 for a much smaller image (names come from Teams only).
ARG DIARIZATION=1
RUN if [ "$DIARIZATION" = "1" ]; then \
      pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu \
      && pip install pyannote.audio==4.1.1 ; fi

RUN useradd -m app && mkdir -p /data && chown app /data
COPY --chown=app app /srv/app
COPY --chown=app entrypoint.sh /srv/entrypoint.sh

USER app
WORKDIR /srv
ENV DATA_DIR=/data DISPLAY=:99
EXPOSE 8080
ENTRYPOINT ["tini", "--", "/srv/entrypoint.sh"]
