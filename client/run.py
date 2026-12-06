"""Launch the source edition with an isolated per-user data directory."""
import os
from pathlib import Path

# Respect an explicit developer/test override, never read the release app's records.
local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
os.environ.setdefault("LESSONSCRIBE_DATA_DIR", str((local / "LecsideSource").resolve()))

from lesson_scribe.app import main

if __name__ == "__main__":
    main()
