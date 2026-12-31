"""Sound effects for the Dela3 VPN app.

The connect and disconnect cues are small bundled MP3 files in the
``sounds`` folder next to this module (CC0 Kenney Interface Sounds, see
``sounds/CREDITS.md``), with WAV copies for Windows' winsound. They are
already mastered quiet; playback is also scaled down a little so the chime
stays soft. Playback runs on a short-lived worker thread through the first
available player: winsound on Windows, PipeWire/Pulse/ffplay/mpv/aplay on
Linux.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from api import IS_WINDOWS, resource_dir

# Peak volume for the players, roughly 0.60 (-4.4 dB) on top of the
# already quiet files.
PLAY_VOLUME = 0.60

# (program, extra args for soft playback). The {file} placeholder is
# replaced with the MP3 path.
PLAYERS = [
    ("pw-play", ["--volume=0.60", "{file}"]),
    ("paplay", ["--volume=39322", "{file}"]),
    ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", "60", "{file}"]),
    ("mpv", ["--no-video", "--really-quiet", "--volume=60", "{file}"]),
    ("aplay", ["-q", "{file}"]),
]


# --------------------------------------------------------------------------
# preferences (this app's own settings, separate from the core config)
# --------------------------------------------------------------------------
class Prefs:
    def __init__(self, path: Path | str | None = None):
        if IS_WINDOWS:
            base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            default = base / "Dela3 VPN" / "prefs.json"
        else:
            base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
            default = base / "dela3-vpn" / "prefs.json"
        self.path = Path(path) if path else default
        self.data = {"sound": True}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except Exception:
            pass

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass


# --------------------------------------------------------------------------
# playback
# --------------------------------------------------------------------------
class Sounds:
    def __init__(self, prefs: Prefs, asset_dir: Path | str | None = None):
        self.prefs = prefs
        self.enabled = bool(prefs.get("sound", True))
        self.asset_dir = Path(asset_dir) if asset_dir else resource_dir() / "sounds"
        self._player: list[str] | None = None
        self._lock = threading.Lock()
        self._ready = False

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)
        self.prefs.set("sound", self.enabled)

    def _find_player(self):
        if IS_WINDOWS:
            try:
                import winsound  # noqa: F401
            except Exception:
                return None
            return ["winsound"]
        override = os.environ.get("DELA3_VPN_SOUND_PLAYER")
        if override and shutil.which(override):
            exe = shutil.which(override)
            return [exe, "--volume=0.60", "{file}"] if exe.endswith("pw-play") else [exe, "{file}"]
        for name, args in PLAYERS:
            exe = shutil.which(name)
            if exe:
                return [exe] + args
        return None

    def prepare(self):
        """Locate a player. Safe to call from a worker thread."""
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            self._player = self._find_player()
            self._ready = True

    def file_for(self, name: str) -> Path | None:
        if name not in ("connect", "disconnect"):
            return None
        suffix = "wav" if self._player == ["winsound"] else "mp3"
        path = self.asset_dir / f"{name}.{suffix}"
        if not path.is_file() and suffix == "wav":
            path = self.asset_dir / f"{name}.mp3"
        return path if path.is_file() else None

    def play(self, name: str):
        """Fire and forget: play 'connect' or 'disconnect' on a worker thread."""
        if not self.enabled or name not in ("connect", "disconnect"):
            return
        threading.Thread(target=self._worker, args=(name,), daemon=True).start()

    def _worker(self, name: str):
        self.prepare()
        player = self._player
        path = self.file_for(name)
        if not player or path is None:
            return
        if player == ["winsound"]:
            try:
                import winsound
                if path.suffix.lower() == ".wav":
                    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            except Exception:
                pass
            return
        cmd = [path.as_posix() if part == "{file}" else part for part in player]
        # Serialise playback so rapid toggles do not overlap into noise.
        with self._lock:
            try:
                subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=6, check=False)
            except Exception:
                pass


def _selftest():
    import sys
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/opencode/snd")
    out.mkdir(parents=True, exist_ok=True)
    prefs = Prefs(out / "prefs.json")
    sounds = Sounds(prefs)
    sounds.prepare()
    print("player:", sounds._player)
    for name in ("connect", "disconnect"):
        path = sounds.file_for(name)
        print(name, path, path.stat().st_size if path else 0, "bytes")
        if len(sys.argv) > 2 and sys.argv[2] == "play" and path:
            sounds.play(name)
            import time
            time.sleep(1.6)


if __name__ == "__main__":
    _selftest()
