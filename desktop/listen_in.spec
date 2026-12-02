# PyInstaller recipe for the portable app:  pyinstaller desktop/listen_in.spec
# Produces dist/Listen-In/ (a folder you can zip, copy and run anywhere; no installer).
import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.dirname(SPECPATH)  # repo root (this file lives in desktop/)

datas, binaries, hiddenimports = [], [], []
# Packages with native libraries or data files PyInstaller can't discover on its own.
for pkg in ("faster_whisper", "ctranslate2", "sherpa_onnx", "soundcard", "onnxruntime", "tokenizers", "av"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += [
    "core", "core.config", "core.audio", "core.assemble", "core.diarize", "core.timeline", "core.transcribe",
    "desktop", "desktop.gui", "desktop.notes", "desktop.process", "desktop.recorder", "desktop.selftest",
]

a = Analysis(
    [os.path.join(SPECPATH, "main.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # unused heavyweights some dependencies can pull in: keep the download small
    excludes=["torch", "torchaudio", "pyannote", "playwright", "fastapi", "uvicorn", "starlette",
              "matplotlib", "pandas", "scipy", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Listen-In",
    console=False,  # a window app; --selftest writes its report to selftest.txt
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Listen-In", upx=False)
