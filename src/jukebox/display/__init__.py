"""Display: shows cover and track text. Boxes without a display use NullDisplay and nothing else changes."""
from __future__ import annotations

import logging
import queue
import threading
from typing import Protocol

from ..events import Event, EventBus

log = logging.getLogger(__name__)


class Display(Protocol):
    def show_track(self, title: str, artist: str = "", cover_url: str | None = None) -> None: ...
    def show_idle(self) -> None: ...
    def show_note(self, text: str) -> None: ...      # a short line over what is shown now (idle time)
    def clear(self) -> None: ...
    def close(self) -> None: ...


class NullDisplay:
    idle_picture = None
    idle_on_pause = False

    def show_track(self, title: str, artist: str = "", cover_url: str | None = None) -> None:
        pass

    def show_idle(self) -> None:
        pass

    def show_note(self, text: str) -> None:
        pass

    def clear(self) -> None:
        pass

    def close(self) -> None:
        pass


class ScreenDisplay:
    """Renders in a worker thread, so downloading a cover never blocks cards or buttons.
    Only the newest request counts: if tracks change quickly, the older ones are dropped."""

    def __init__(self, renderer, driver, fetch=None, idle_picture: str | None = None) -> None:
        self._renderer, self._driver = renderer, driver
        self.idle_picture = idle_picture            # path of the boot / idle picture, if any
        self.idle_on_pause = renderer.s.idle_on_pause
        self._idle_frame = None
        self._base = None                           # the last picture without a note: the note is drawn on a copy
        if fetch is None:
            from .render import fetch_cover
            fetch = fetch_cover
        self._fetch = fetch
        self._q: queue.Queue = queue.Queue(maxsize=1)
        self._cache: tuple[str, object] | None = None
        self._thread = threading.Thread(target=self._run, name="display", daemon=True)
        self._thread.start()

    def _put(self, item) -> None:
        try:
            self._q.get_nowait()                  # drop an older, not yet handled request
        except queue.Empty:
            pass
        self._q.put(item)

    def show_track(self, title: str, artist: str = "", cover_url: str | None = None) -> None:
        self._put(("track", title, artist, cover_url))

    def show_idle(self) -> None:
        self._put(("idle",))

    def show_note(self, text: str) -> None:
        """Put a line over the current picture. It never pushes out a track or idle picture that is still waiting."""
        try:
            self._q.put_nowait(("note", text))
        except queue.Full:
            pass

    def clear(self) -> None:
        self._put(("clear",))

    def close(self) -> None:
        self._put(("close",))
        self._thread.join(timeout=5)

    def _cover(self, url: str | None):
        if not url:
            return None
        if self._cache and self._cache[0] == url:
            return self._cache[1]
        try:
            img = self._fetch(url)
        except Exception as exc:                  # network, bad image: show the text without a cover
            log.warning("cover not loaded: %s", exc)
            return None
        self._cache = (url, img)
        return img

    def _idle(self):
        if self._idle_frame is None:
            try:
                from PIL import Image
                with Image.open(self.idle_picture) as pic:
                    self._idle_frame = self._renderer.idle(pic.convert("RGB"))
            except Exception as exc:                  # missing file, bad image: blank screen instead
                log.warning("idle picture %s not shown: %s", self.idle_picture, exc)
                self._idle_frame = self._renderer.blank()
        return self._idle_frame

    def _run(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item[0] == "close":
                    self._driver.close()
                    return
                if item[0] == "note":
                    base = self._base if self._base is not None else self._renderer.blank()
                    self._driver.show(self._renderer.with_note(base, item[1]))
                    continue
                if item[0] == "clear":
                    self._base = self._renderer.blank()
                elif item[0] == "idle":
                    self._base = self._idle() if self.idle_picture else self._renderer.blank()
                else:
                    _, title, artist, url = item
                    self._base = self._renderer.render(self._cover(url), title, artist)
                self._driver.show(self._base)
            except Exception:
                log.exception("display update failed")


IDLE_NAMES = [f"idle.{ext}" for ext in ("jpg", "jpeg", "png", "webp")]


def find_idle_picture(section: dict, base_dir=None, local_dir=None) -> str | None:
    """[display] idle_image if set (relative: next to the real config.toml), otherwise by convention a file
    idle.jpg / idle.png in the configuration folder (~/.config/jukebox), which is never part of the repository."""
    from pathlib import Path
    named = str(section.get("idle_image") or "")
    if named:
        path = Path(named).expanduser()
        if not path.is_absolute() and base_dir is not None:
            path = Path(base_dir) / path
        return str(path)
    if local_dir is not None:
        for name in IDLE_NAMES:
            if (Path(local_dir) / name).is_file():
                return str(Path(local_dir) / name)
    return None


def build_display(section: dict, base_dir=None, local_dir=None) -> Display:
    """The display described by the [display] section; NullDisplay (with an error in the log) if the
    hardware or packages are missing, so that the rest of the box keeps working."""
    from ..config import ConfigError
    from .settings import DisplaySettings
    try:
        settings = DisplaySettings.from_section(section)
    except ConfigError as exc:
        log.error("display disabled: %s", exc)
        return NullDisplay()
    try:
        from .ili9341 import ILI9341
        from .render import Renderer
        renderer = Renderer(settings)
        idle = find_idle_picture(section, base_dir, local_dir)
        return ScreenDisplay(renderer, ILI9341(settings), idle_picture=idle)
    except Exception as exc:                      # missing PIL/spidev/gpiod, no SPI device, ...
        log.error("display disabled: %s", exc)
        return NullDisplay()


def bind(display: Display, bus: EventBus) -> None:
    """Connect a display to the events that carry track information."""
    def on_track(event: Event) -> None:
        display.show_track(event.data.get("title", ""), event.data.get("artist", ""), event.data.get("cover_url"))

    def on_playing(event: Event) -> None:
        if event.data.get("name"):                # started by a card: name now, track info follows
            display.show_track(event.data["name"], "", None)

    bus.subscribe("track", on_track)
    bus.subscribe("playing", on_playing)
    if getattr(display, "idle_picture", None):        # a picture for boot and for "nothing playing"
        bus.subscribe("boot", lambda _e: display.show_idle())
        bus.subscribe("stopped", lambda _e: display.show_idle())
        if getattr(display, "idle_on_pause", False):
            bus.subscribe("paused", lambda _e: display.show_idle())
    else:
        bus.subscribe("stopped", lambda _e: display.clear())
    bus.subscribe("shutdown", lambda _e: display.clear())


def bind_update_notice(display: Display, bus: EventBus, seconds: float = 8.0) -> None:
    """Show "Update <old> -> <new>" for a few seconds after an update, then go back to the idle picture or a blank
    screen, unless a track has been shown in the meantime."""
    import threading
    shown = {"notice": False}

    def on_updated(event: Event) -> None:
        shown["notice"] = True
        display.show_track(f"Update {event.data.get('old', '?')} \u2192 {event.data.get('new', '?')}", "", None)

        def back() -> None:
            if shown["notice"]:                       # nothing else was shown since
                shown["notice"] = False
                display.show_idle() if getattr(display, "idle_picture", None) else display.clear()
        timer = threading.Timer(seconds, back)
        timer.daemon = True
        timer.start()

    bus.subscribe("updated", on_updated)
    bus.subscribe("track", lambda _e: shown.update(notice=False))
    bus.subscribe("playing", lambda _e: shown.update(notice=False))


def bind_idle_note(display: Display, status, bus: EventBus, first_after: float = 60.0) -> None:
    """While the sleep timer is on and nothing has played for a minute, show "Idle 5 min, off in 10 min" over whatever
    the display shows, refreshed when the minute changes. ``status`` returns the dict of ``SleepTimer.status``."""
    if not hasattr(display, "show_note"):
        return
    state = {"text": None, "down": False}

    def on_tick(_event: Event) -> None:
        if state["down"]:
            return
        s = status()
        idle, remaining = s["idle_seconds"], s["remaining_seconds"]
        if not s["minutes"] or idle is None or idle < first_after or remaining is None:
            state["text"] = None                    # playing, timer off or not idle long enough: nothing to show
            return
        left = -(-int(remaining) // 60)             # round up, so "0 min" never shows while there is time left
        text = f"Idle {int(idle // 60)} min, off in {left} min" if left else "Idle, switching off now"
        if text != state["text"]:
            state["text"] = text
            display.show_note(text)

    bus.subscribe("tick", on_tick)
    bus.subscribe("shutdown", lambda _e: state.update(down=True))
