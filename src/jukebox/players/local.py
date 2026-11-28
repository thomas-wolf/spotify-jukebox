"""Local audio folders, played by mpv over its JSON IPC socket (stdlib only)."""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from .base import Player, PlayerError

log = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".m4b",
                    ".aac", ".wav", ".wma", ".aiff", ".ac3"}


class Mpv(Protocol):
    def command(self, *args: Any) -> Any: ...
    def close(self) -> None: ...


class MpvClient:
    """Starts mpv in idle mode and talks JSON IPC to it."""

    def __init__(self, binary: str = "mpv", volume: int = 30) -> None:
        self._dir = tempfile.mkdtemp(prefix="jukebox-mpv-")
        self._sock_path = os.path.join(self._dir, "ipc.sock")
        try:
            self._proc = subprocess.Popen(
                [binary, "--idle=yes", "--no-video", "--no-terminal", "--really-quiet",
                 f"--volume={volume}", f"--input-ipc-server={self._sock_path}"],
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            raise PlayerError(f"{binary!r} not found; install mpv") from None
        self._lock = threading.Lock()
        self._req = 0
        self._sock = self._connect()
        self._buf = b""

    def _connect(self) -> socket.socket:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise PlayerError("mpv exited during start-up")
            try:
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(5)
                s.connect(self._sock_path)
                return s
            except OSError:
                time.sleep(0.05)
        raise PlayerError("mpv IPC socket did not appear")

    def command(self, *args: Any) -> Any:
        with self._lock:
            self._req += 1
            rid = self._req
            self._sock.sendall(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
            while True:
                while b"\n" not in self._buf:
                    chunk = self._sock.recv(4096)
                    if not chunk:
                        raise PlayerError("mpv closed the IPC socket")
                    self._buf += chunk
                line, self._buf = self._buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("request_id") == rid:
                    if msg.get("error") != "success":
                        raise PlayerError(f"mpv {args[0]}: {msg.get('error')}")
                    return msg.get("data")

    def close(self) -> None:
        try:
            self._sock.close()
        finally:
            self._proc.terminate()


def natural_key(path: Path) -> list[Any]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(path))]


class LocalPlayer(Player):
    name = "local"

    SEEK_RETRIES = 20          # 20 x 0.1 s: mpv needs a moment to load a file before it can seek
    SEEK_WAIT = 0.1

    def __init__(self, mpv: Mpv, root: Path, state_file: Path) -> None:
        self._mpv = mpv
        self._root = root.resolve()
        self._state_file = state_file
        self._current: str | None = None
        self._stream: str | None = None       # URL of the web radio / stream that is loaded
        self._playing = False

    # -- resume state ------------------------------------------------------
    def _load_state(self) -> dict[str, Any]:
        try:
            return json.loads(self._state_file.read_text())
        except (OSError, ValueError):
            return {}

    def _save_position(self) -> None:
        if not self._current:
            return
        try:
            index = self._mpv.command("get_property", "playlist-pos")
            seconds = self._mpv.command("get_property", "time-pos")
        except PlayerError:
            return
        if index is None or index < 0:
            return
        state = self._load_state()
        state[self._current] = {"index": index, "time": seconds or 0}
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        self._state_file.write_text(json.dumps(state))

    # -- Player API --------------------------------------------------------
    def resolve(self, target: str) -> list[Path]:
        kind, _, rel = target.partition(":")
        if kind not in ("folder", "file") or not rel:
            raise PlayerError(f"not a local target: {target!r}")
        path = (self._root / rel).resolve()
        if not path.is_relative_to(self._root):
            raise PlayerError(f"{target!r} points outside {self._root}")
        if kind == "file":
            if not path.is_file():
                raise PlayerError(f"no such file: {path}")
            return [path]
        if not path.is_dir():
            raise PlayerError(f"no such folder: {path}")
        files = sorted((p for p in path.rglob("*") if p.suffix.lower() in AUDIO_EXTENSIONS),
                       key=natural_key)
        if not files:
            raise PlayerError(f"no audio files in {path}")
        return files

    def play(self, target: str) -> None:
        if target.startswith("stream:"):
            return self._play_stream(target[len("stream:"):].strip())
        files = self.resolve(target)
        self._save_position()
        self._mpv.command("loadfile", str(files[0]), "replace")
        for f in files[1:]:
            self._mpv.command("loadfile", str(f), "append")
        # mpv starts playing at loadfile, so the bookkeeping must be right BEFORE the fragile resume step below:
        # an error there used to leave `_playing` False while mpv played, and the router then never stopped it.
        self._current = target
        self._stream = None
        self._playing = True
        saved = self._load_state().get(target)
        if saved and saved["index"] < len(files):
            self._restore_position(saved["index"], saved["time"])
        self._mpv.command("set_property", "pause", False)

    def _restore_position(self, index: int, seconds: float) -> None:
        """Jump to the saved track and time. Best effort: right after loadfile mpv may not have the file yet and
        refuses to seek, so retry for a moment; if it still fails, play from the start of that track."""
        try:
            self._mpv.command("set_property", "playlist-pos", index)
        except PlayerError:
            log.warning("could not restore the playlist position", exc_info=True)
            return
        for _ in range(self.SEEK_RETRIES):
            try:
                self._mpv.command("seek", seconds, "absolute")
                return
            except PlayerError:
                time.sleep(self.SEEK_WAIT)
        log.warning("could not seek to the saved time %.1f s, playing from the start of the track", seconds)

    def _play_stream(self, url: str) -> None:
        if not url.startswith(("http://", "https://")):
            raise PlayerError(f"not a web stream URL: {url!r}")
        self._save_position()                     # resume point of a folder that was playing before
        self._mpv.command("loadfile", url, "replace")
        self._mpv.command("set_property", "pause", False)
        self._current, self._stream, self._playing = None, url, True

    def pause(self) -> None:
        if self._stream:                          # a live stream cannot be paused: drop it, resume reloads it
            self._mpv.command("stop")
            self._playing = False
            return
        self._mpv.command("set_property", "pause", True)
        self._save_position()
        self._playing = False

    def resume(self) -> None:
        if self._stream:
            self._mpv.command("loadfile", self._stream, "replace")
            self._mpv.command("set_property", "pause", False)
            self._playing = True
            return
        self._mpv.command("set_property", "pause", False)
        self._playing = True

    def stop(self) -> None:
        self._save_position()
        self._mpv.command("stop")
        self._playing = False

    def next(self) -> None:
        if not self._stream:
            self._mpv.command("playlist-next", "weak")

    def prev(self) -> None:
        if not self._stream:
            self._mpv.command("playlist-prev", "weak")

    def seek(self, seconds: float) -> None:
        if not self._stream:
            self._mpv.command("seek", seconds, "relative")

    def set_volume(self, volume: int) -> None:
        self._mpv.command("set_property", "volume", max(0, min(100, volume)))

    def is_playing(self) -> bool:
        return self._playing

    def current_track(self) -> dict[str, Any] | None:
        """File that mpv is playing now: path, title, artist, album (tags as mpv reads them), paused."""
        try:
            path = self._mpv.command("get_property", "path")
            if not path:
                return None
            tags = self._mpv.command("get_property", "metadata") or {}
            paused = bool(self._mpv.command("get_property", "pause"))
        except PlayerError:
            return None
        low = {str(k).lower(): str(v) for k, v in tags.items()} if isinstance(tags, dict) else {}
        if str(path).startswith(("http://", "https://")):              # web radio: station and current song
            return {"path": str(path), "stream": True, "paused": paused,
                    "title": low.get("icy-title", "") or low.get("title", ""),
                    "artist": low.get("icy-name", "") or low.get("name", ""), "album": ""}
        return {"path": str(path), "title": low.get("title", ""),
                "artist": low.get("artist") or low.get("album_artist") or low.get("albumartist") or "",
                "album": low.get("album", ""), "paused": paused}

    def close(self) -> None:
        self._save_position()
        self._mpv.close()
