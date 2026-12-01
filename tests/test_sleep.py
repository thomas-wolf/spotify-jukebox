"""Sleep timer: idle tracking, switching off, the saved setting, the web page and the idle note on the display."""

import json
import threading
import urllib.error
import urllib.request

import pytest
from PIL import Image

from fakes import Clock, FakePlayer
from jukebox import events as ev
from jukebox.app import App
from jukebox.config import Card, ConfigError, load_config
from jukebox.display import NullDisplay, ScreenDisplay, bind_idle_note
from jukebox.display.render import Renderer
from jukebox.display.settings import DisplaySettings
from jukebox.events import EventBus
from jukebox.players import PlayerRouter
from jukebox.sleeptimer import GRACE_SECONDS, SleepTimer, Ticker
from jukebox.web import Web


def make(tmp_path, minutes=10):
    clock, bus, player = Clock(), EventBus(), FakePlayer("spotify")
    timer = SleepTimer(PlayerRouter({"spotify": player}), bus, tmp_path / "sleep.json", minutes, clock=clock)
    timer.bind(bus)
    posted = []
    bus.subscribe(ev.ACTION, lambda e: posted.append((e.data["name"], e.data.get("args"))))
    return timer, bus, player, clock, posted


def tick(bus, n=1):
    for _ in range(n):
        bus.post(ev.TICK)
    bus.drain(lambda e: None)


def test_a_fresh_box_counts_as_idle_and_switches_off_after_the_limit(tmp_path):
    timer, bus, _, clock, posted = make(tmp_path, minutes=10)
    clock.now += 9 * 60 + 59
    tick(bus)
    assert posted == [] and timer.idle_seconds() == pytest.approx(599)
    clock.now += 2
    tick(bus)
    assert posted == [("shutdown", {})]


def test_it_switches_off_only_once(tmp_path):
    timer, bus, _, clock, posted = make(tmp_path, minutes=1)
    clock.now += 61
    tick(bus, 3)
    assert posted == [("shutdown", {})]


def test_playing_resets_the_idle_time_and_pause_starts_it_again(tmp_path):
    timer, bus, player, clock, posted = make(tmp_path, minutes=10)
    clock.now += 8 * 60
    player.playing = True
    bus.post(ev.PLAYING, target="spotify:playlist:a")
    bus.drain(lambda e: None)
    assert timer.idle_seconds() is None and timer.remaining_seconds() is None
    clock.now += 30 * 60
    tick(bus)
    assert posted == []                                # a long playback never counts as idle
    player.playing = False
    bus.post(ev.PAUSED)
    bus.drain(lambda e: None)
    assert timer.idle_seconds() == 0
    clock.now += 10 * 60 + 1
    tick(bus)
    assert posted == [("shutdown", {})]


def test_playback_started_outside_the_box_counts_as_playing(tmp_path):
    timer, bus, player, clock, posted = make(tmp_path, minutes=5)
    clock.now += 4 * 60
    player.playing = True                              # started from the Spotify app: no event on the bus
    tick(bus)
    assert timer.idle_seconds() is None
    clock.now += 60 * 60
    tick(bus)
    assert posted == []


def test_a_new_playback_after_the_shutdown_was_requested_arms_it_again(tmp_path):
    timer, bus, player, clock, posted = make(tmp_path, minutes=1)
    clock.now += 61
    tick(bus)
    player.playing = True
    bus.post(ev.PLAYING)
    bus.drain(lambda e: None)
    player.playing = False
    bus.post(ev.STOPPED)
    bus.drain(lambda e: None)
    clock.now += 61
    tick(bus)
    assert len(posted) == 2


def test_zero_minutes_never_switches_off(tmp_path):
    timer, bus, _, clock, posted = make(tmp_path, minutes=0)
    clock.now += 24 * 3600
    tick(bus)
    assert posted == [] and timer.remaining_seconds() is None
    assert timer.status() == {"minutes": 0, "idle_seconds": 86400.0, "remaining_seconds": None}


def test_a_player_that_cannot_answer_is_not_taken_for_idle(tmp_path):
    timer, bus, player, clock, posted = make(tmp_path, minutes=1)
    player.is_playing = lambda: 1 / 0
    clock.now += 10 * 60
    tick(bus)
    assert posted == []


def test_remaining_time_counts_down(tmp_path):
    timer, _, _, clock, _ = make(tmp_path, minutes=10)
    clock.now += 4 * 60
    assert timer.remaining_seconds() == pytest.approx(6 * 60)
    assert timer.status() == {"minutes": 10, "idle_seconds": 240.0, "remaining_seconds": 360.0}


def test_setting_is_saved_and_wins_over_the_config_value(tmp_path):
    timer, *_ = make(tmp_path, minutes=10)
    assert timer.set_minutes(25) == 25
    assert json.loads((tmp_path / "sleep.json").read_text()) == {"minutes": 25}
    again, *_ = make(tmp_path, minutes=10)
    assert again.minutes == 25
    again.set_minutes(0)
    assert make(tmp_path, minutes=10)[0].minutes == 0      # "off" is a saved choice, too


@pytest.mark.parametrize("bad", [-1, 1441, 2.5, "10", True, None])
def test_invalid_minutes_are_rejected_and_change_nothing(tmp_path, bad):
    timer, *_ = make(tmp_path, minutes=10)
    with pytest.raises(ValueError):
        timer.set_minutes(bad)
    assert timer.minutes == 10 and not (tmp_path / "sleep.json").exists()


@pytest.mark.parametrize("content", ["not json", "[]", '{"minutes": "x"}', '{"minutes": 99999}', '{"minutes": true}'])
def test_a_broken_setting_file_falls_back_to_the_config_value(tmp_path, content):
    (tmp_path / "sleep.json").write_text(content)
    assert make(tmp_path, minutes=7)[0].minutes == 7


def test_changing_the_minutes_gives_a_grace_period_before_a_shutdown(tmp_path):
    timer, bus, _, clock, posted = make(tmp_path, minutes=60)
    clock.now += 30 * 60
    timer.set_minutes(5)                              # already idle for longer than the new limit
    tick(bus)
    assert posted == []
    assert timer.remaining_seconds() == pytest.approx(GRACE_SECONDS)
    clock.now += GRACE_SECONDS + 1
    tick(bus)
    assert posted == [("shutdown", {})]


def test_the_shutdown_action_runs_the_normal_shutdown(tmp_path):
    cfg, bus, player, ran = load_config(None), EventBus(), FakePlayer("spotify"), []
    cfg.section("sounds")["shutdown_wait"] = 0
    app = App(cfg, {}, PlayerRouter({"spotify": player}), bus, run=lambda cmd: ran.append(cmd))
    clock = Clock()
    timer = SleepTimer(app.players, bus, tmp_path / "s.json", 1, clock=clock)
    timer.bind(bus)
    clock.now += 61
    bus.post(ev.TICK)
    bus.drain(app.handle)
    bus.drain(app.handle)
    assert ran == [["systemctl", "poweroff"]]


def test_ticker_posts_ticks_until_stopped():
    bus, got = EventBus(), threading.Event()
    bus.subscribe(ev.TICK, lambda e: got.set())
    t = Ticker(bus, interval=0.01)
    t.start()
    try:
        for _ in range(100):
            bus.drain(lambda e: None)
            if got.wait(0.02):
                break
        assert got.is_set()
    finally:
        t.stop()
        t.join(1)
    assert not t.is_alive()


# -- config -------------------------------------------------------------------------------------

def test_config_defaults_and_validation(tmp_path):
    cfg = load_config(None)
    assert cfg.section("sleep") == {"minutes": 0, "display": True}
    for text in ("[sleep]\nminutes = -1\n", "[sleep]\nminutes = 1441\n", "[sleep]\nminutes = 'x'\n",
                 "[sleep]\nminutes = 1.5\n", "[sleep]\nminutes = true\n", "[sleep]\ndisplay = 'yes'\n"):
        p = tmp_path / "c.toml"
        p.write_text(text)
        with pytest.raises(ConfigError):
            load_config(p)
    p = tmp_path / "ok.toml"
    p.write_text("[sleep]\nminutes = 45\n")
    assert load_config(p).section("sleep") == {"minutes": 45, "display": True}


# -- web ----------------------------------------------------------------------------------------

@pytest.fixture
def web(tmp_path):
    bus = EventBus()
    app = App(load_config(None), {"A": Card("A", "x", play="spotify:playlist:a")},
              PlayerRouter({"spotify": FakePlayer("spotify")}), bus)
    w = Web(app, tmp_path / "cards.toml", tmp_path / "music", "127.0.0.1", 0)
    w.start()
    yield w, app, tmp_path
    w.stop()


def call(w, method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{w.port}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_state_has_no_sleep_info_without_a_timer_and_post_is_refused(web):
    w, *_ = web
    assert call(w, "GET", "/api/state")[1]["sleep"] is None
    code, body = call(w, "POST", "/api/sleep", {"minutes": 5})
    assert code == 404 and "error" in body


def test_state_shows_the_idle_time_and_post_sets_the_minutes(web):
    w, app, tmp = web
    clock = Clock()
    app.sleep = SleepTimer(app.players, app.bus, tmp / "sleep.json", 0, clock=clock)
    clock.now += 125
    sleep = call(w, "GET", "/api/state")[1]["sleep"]
    assert sleep == {"minutes": 0, "idle_seconds": 125.0, "remaining_seconds": None}
    code, body = call(w, "POST", "/api/sleep", {"minutes": 30})
    assert code == 200 and body["minutes"] == 30 and body["remaining_seconds"] == pytest.approx(30 * 60 - 125)
    assert app.sleep.minutes == 30 and json.loads((tmp / "sleep.json").read_text()) == {"minutes": 30}
    assert call(w, "GET", "/api/state")[1]["sleep"]["minutes"] == 30


@pytest.mark.parametrize("body", [{"minutes": -5}, {"minutes": 99999}, {"minutes": "ten"}, {"minutes": 1.5}, {}])
def test_post_rejects_bad_minutes(web, body):
    w, app, tmp = web
    app.sleep = SleepTimer(app.players, app.bus, tmp / "sleep.json", 15)
    code, resp = call(w, "POST", "/api/sleep", body)
    assert code == 400 and "error" in resp and app.sleep.minutes == 15


def test_post_needs_json(web):
    w, app, tmp = web
    app.sleep = SleepTimer(app.players, app.bus, tmp / "sleep.json", 15)
    req = urllib.request.Request(f"http://127.0.0.1:{w.port}/api/sleep", method="POST", data=b"minutes=1",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req)
    assert err.value.code == 400 and app.sleep.minutes == 15


def test_page_has_the_sleep_section():
    from jukebox._page import PAGE
    assert 'id="sleepbox"' in PAGE and "/api/sleep" in PAGE


# -- display ------------------------------------------------------------------------------------

class NoteDisplay:
    def __init__(self): self.notes = []
    def show_note(self, text): self.notes.append(text)


def sleep_state(minutes=10, idle=0.0, remaining=None):
    state = {"minutes": minutes, "idle_seconds": idle, "remaining_seconds": remaining}
    return state, lambda: state


def run_tick(bus):
    bus.post(ev.TICK)
    bus.drain(lambda e: None)


def test_idle_note_appears_after_a_minute_and_changes_with_the_minute():
    bus, d = EventBus(), NoteDisplay()
    state, status = sleep_state(minutes=10)
    bind_idle_note(d, status, bus)
    state.update(idle_seconds=59, remaining_seconds=541)
    run_tick(bus)
    assert d.notes == []                                          # not yet
    state.update(idle_seconds=61, remaining_seconds=539)
    run_tick(bus)
    run_tick(bus)                                                 # same minute: not drawn twice
    assert d.notes == ["Idle 1 min, off in 9 min"]
    state.update(idle_seconds=125, remaining_seconds=475)
    run_tick(bus)
    assert d.notes[-1] == "Idle 2 min, off in 8 min"
    state.update(idle_seconds=599, remaining_seconds=1)
    run_tick(bus)
    assert d.notes[-1] == "Idle 9 min, off in 1 min"
    state.update(idle_seconds=600, remaining_seconds=0)
    run_tick(bus)
    assert d.notes[-1] == "Idle, switching off now"


def test_idle_note_starts_over_after_playback_and_is_silent_when_off():
    bus, d = EventBus(), NoteDisplay()
    state, status = sleep_state(minutes=10)
    bind_idle_note(d, status, bus)
    state.update(idle_seconds=70, remaining_seconds=530)
    run_tick(bus)
    state.update(idle_seconds=None, remaining_seconds=None)                       # playing
    run_tick(bus)
    state.update(idle_seconds=70, remaining_seconds=530)                          # idle again, same minute as before
    run_tick(bus)
    assert d.notes == ["Idle 1 min, off in 9 min"] * 2
    off, off_status = sleep_state(minutes=0, idle=500, remaining=None)
    bus2, d2 = EventBus(), NoteDisplay()
    bind_idle_note(d2, off_status, bus2)
    run_tick(bus2)
    assert d2.notes == []


def test_idle_note_stops_when_the_box_goes_down():
    bus, d = EventBus(), NoteDisplay()
    state, status = sleep_state(minutes=10, idle=300, remaining=300)
    bind_idle_note(d, status, bus)
    bus.post(ev.SHUTDOWN)
    run_tick(bus)
    assert d.notes == []


def test_idle_note_is_skipped_for_a_display_without_notes():
    bus = EventBus()
    class Old:
        def show_track(self, *a): pass
    bind_idle_note(Old(), lambda: {"minutes": 1, "idle_seconds": 99, "remaining_seconds": 5}, bus)
    run_tick(bus)                                                 # nothing subscribed, nothing raised


class FakeDriver:
    def __init__(self): self.frames, self.seen = [], threading.Event()
    def show(self, img): self.frames.append(img); self.seen.set()
    def close(self): pass


def wait_frames(drv, n):
    for _ in range(300):
        if len(drv.frames) >= n:
            return
        threading.Event().wait(0.01)
    raise AssertionError(f"only {len(drv.frames)} frames")


def test_renderer_note_changes_only_the_top_band_of_a_copy():
    r = Renderer(DisplaySettings.from_section({"margins": {"top": 10}}))
    base = Image.new("RGB", (r.lw, r.lh), (200, 200, 200))
    out = r.with_note(base, "Idle 3 min, off in 7 min")
    assert out is not base and out.size == base.size
    assert base.getpixel((5, 5)) == (200, 200, 200)               # the original is untouched
    assert out.getpixel((r.vis.x + 2, r.vis.y + 2)) != (200, 200, 200)       # dark band
    assert out.getpixel((r.vis.x + 2, r.vis.y + r.vis.h - 2)) == (200, 200, 200)   # bottom untouched
    assert out.getpixel((2, 2)) == (200, 200, 200)                # above the visible area: untouched


def test_screen_display_draws_the_note_on_the_current_picture_and_a_new_track_removes_it():
    drv = FakeDriver()
    d = ScreenDisplay(Renderer(DisplaySettings.from_section({})), drv, fetch=lambda u: Image.new("RGB", (50, 50), (9, 9, 9)))
    d.show_track("T", "A", "http://x/c.jpg")
    wait_frames(drv, 1)
    d.show_note("Idle 2 min, off in 8 min")
    wait_frames(drv, 2)
    d.show_track("T2", "A", "http://x/c.jpg")
    wait_frames(drv, 3)
    d.close()
    plain, noted, next_track = drv.frames
    assert plain.tobytes() != noted.tobytes()                     # the note is on the picture
    assert next_track.tobytes() != noted.tobytes()                # and gone with the next track
    assert d._base is next_track


def test_note_on_a_blank_screen_and_null_display():
    drv = FakeDriver()
    d = ScreenDisplay(Renderer(DisplaySettings.from_section({})), drv)
    d.show_note("Idle 1 min, off in 9 min")                       # nothing shown yet: drawn on black
    wait_frames(drv, 1)
    d.close()
    assert drv.frames[0].getpixel((0, 0)) == (0, 0, 0) and drv.frames[0].getbbox()
    NullDisplay().show_note("x")
