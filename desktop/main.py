"""Entry point for the portable Windows app (also runs on Linux/macOS for development).

Keeps everything next to the program, so the folder can live on a USB stick or in
Documents: <app folder>/Listen-In data/{meetings, models, settings.json, listen-in.log}.
"""

import logging
import os
import sys
from pathlib import Path


def _data_dir() -> Path:
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    d = base / "Listen-In data"
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / ".write-test").write_text("ok")
        (d / ".write-test").unlink()
        return d
    except OSError:  # e.g. unzipped into Program Files: fall back to the user profile
        d = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Listen-In"
        d.mkdir(parents=True, exist_ok=True)
        return d


def main() -> int:
    if sys.platform == "win32":  # real pixel coordinates for window capture on scaled displays
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    data = Path(os.environ.get("LISTEN_IN_DATA") or _data_dir())
    data.mkdir(parents=True, exist_ok=True)
    os.environ["DATA_DIR"] = str(data)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    logging.basicConfig(filename=data / "listen-in.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    if "--selftest" in sys.argv:
        from desktop.selftest import selftest
        return selftest(data)
    from desktop.gui import run
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
