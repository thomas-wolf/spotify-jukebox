import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "packaging" / "jukebox-soloist-update"


def run(tmp_path, reply):
    """Run the script with a fake curl that answers like the jukebox web API (or fails)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(f"#!/bin/sh\n{reply}\n")
    curl.chmod(0o755)
    return subprocess.run(["sh", str(SCRIPT)], env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
                          capture_output=True, text=True)


def test_update_is_postponed_while_music_plays(tmp_path):
    r = run(tmp_path, """echo '{"playing": false, "active": true}'""")
    assert r.returncode == 0 and "postponed" in r.stdout


def test_update_goes_on_when_idle(tmp_path):
    r = run(tmp_path, """echo '{"playing": false, "active": false}'; exit 1""")
    assert "postponed" not in r.stdout          # it then fails on the fake download, which is fine here


def test_update_goes_on_without_web_interface(tmp_path):
    r = run(tmp_path, "exit 7")
    assert "postponed" not in r.stdout
