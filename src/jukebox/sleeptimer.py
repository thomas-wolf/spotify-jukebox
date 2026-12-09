"""Sleep timer: power the box off when nothing has been played for a configurable time.

"Nothing played" means the players report no playback (paused and stopped both count as idle, and so does a
box that was just switched on and never started anything). Playback started from the Spotify app counts as
playing, because the check asks the players instead of relying on the box's own events alone.

The number of minutes comes from ``[sleep] minutes`` in config.toml (0 = never). The web page can change it; that
value is saved in ``<data_dir>/sleep.json`` and wins over config.toml from then on, so a synced config.toml does not
undo it. Everything that touches the players runs on the main loop: a small thread only posts ``tick`` events.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable

from . import events as ev
from .events import EventBus

log = logging.getLogger(__name__)

MAX_MINUTES = 24 * 60
TICK_SECONDS = 5.0
GRACE_SECONDS = 60.0   # after the minutes were changed the box does not switch off for this long (time to correct it)


class SleepTimer:
    def __init__(self, players, bus: EventBus, path: Path, default_minutes: int = 0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.players, self.bus, self.path, self.clock = players, bus, Path(path), clock
        self._lock = threading.Lock()
        self._minutes = self._load(default_minutes)
        self._idle_since: float | None = clock()     # a fresh box counts as idle from the start
        self._hold_until = 0.0
        self._fired = False

    # -- the setting ------------------------------------------------------------------------
    def _load(self, default: int) -> int:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8")).get("minutes")
        except (OSError, ValueError, AttributeError):
            return default
        return value if _valid(value) else default

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"minutes": self._minutes}) + "\n", encoding="utf-8")
        except OSError:
            log.warning("could not write the sleep timer setting to %s", self.path, exc_info=True)

    @property
    def minutes(self) -> int:
        return self._minutes

    def set_minutes(self, value) -> int:
        """Change the setting (0 = off) and remember it. Raises ValueError for anything but a whole number 0..1440."""
        if not _valid(value):
            raise ValueError(f"minutes must be a whole number from 0 to {MAX_MINUTES}")
        with self._lock:
            self._minutes = value
            self._fired = False
            self._hold_until = self.clock() + GRACE_SECONDS
            self._save()
        log.info("sleep timer set to %s", f"{value} min" if value else "off")
        return value

    # -- state ------------------------------------------------------------------------------
    def idle_seconds(self) -> float | None:
        """Seconds without playback, None while something plays."""
        with self._lock:
            return None if self._idle_since is None else max(0.0, self.clock() - self._idle_since)

    def remaining_seconds(self) -> float | None:
        """Seconds until the box switches off, None while something plays or when the timer is off."""
        with self._lock:
            return self._remaining()

    def _remaining(self) -> float | None:
        if self._idle_since is None or not self._minutes:
            return None
        now = self.clock()
        due = max(self._idle_since + self._minutes * 60, self._hold_until)
        return max(0.0, due - now)

    def status(self) -> dict:
        with self._lock:
            now = self.clock()
            return {"minutes": self._minutes,
                    "idle_seconds": None if self._idle_since is None else round(max(0.0, now - self._idle_since), 1),
                    "remaining_seconds": None if (r := self._remaining()) is None else round(r, 1)}

    # -- events (main loop) ------------------------------------------------------------------
    def bind(self, bus: EventBus) -> None:
        bus.subscribe(ev.PLAYING, lambda _e: self._active())
        for name in (ev.PAUSED, ev.STOPPED):
            bus.subscribe(name, lambda _e: self._idle())
        bus.subscribe(ev.TICK, self._on_tick)

    def _active(self) -> None:
        with self._lock:
            self._idle_since, self._fired = None, False

    def _idle(self) -> None:
        with self._lock:
            if self._idle_since is None:
                self._idle_since = self.clock()

    def _on_tick(self, _event=None) -> None:
        try:
            playing = bool(self.players.is_playing())
        except Exception:
            log.debug("sleep timer: could not ask the players, skipping this check", exc_info=True)
            return                                    # unknown is not idle: never switch off on a guess
        if playing:
            self._active()
            return
        self._idle()
        with self._lock:
            remaining = self._remaining()
            if remaining is None or remaining > 0 or self._fired:
                return
            self._fired = True
            idle, minutes = self.clock() - (self._idle_since or 0.0), self._minutes
        log.warning("sleep timer: nothing played for %d min (limit %d min), shutting down", idle // 60, minutes)
        self.bus.post(ev.ACTION, name="shutdown", args={}, source="sleep timer")


class Ticker(threading.Thread):
    """Posts a ``tick`` event every few seconds, so time based logic runs on the main loop like everything else."""

    def __init__(self, bus: EventBus, interval: float = TICK_SECONDS) -> None:
        super().__init__(name="ticker", daemon=True)
        self.bus, self.interval = bus, interval
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.wait(self.interval):
            self.bus.post(ev.TICK)

    def stop(self) -> None:
        self._stop_event.set()


def _valid(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_MINUTES
