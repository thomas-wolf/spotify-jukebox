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


def run_with_soloist(tmp_path, built, args=(), playing=True):
    """Script with a fake installed `soloist -V` of the given build date, a fake curl and a playing jukebox."""
    from datetime import date, timedelta
    d = tmp_path / "soloist"
    d.mkdir()
    exe = d / "soloist"
    day = (date.today() - timedelta(days=built)).strftime("%Y%m%d")
    exe.write_text(f"#!/bin/sh\necho 'soloist 1.3.10.79 build 1 ({day}) (abc) (linux/aarch64)'\n")
    exe.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text("#!/bin/sh\n" + ("""echo '{"active": true}'\n""" if playing else "exit 7\n"))
    curl.chmod(0o755)
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True,
                          env={"PATH": f"{bin_dir}:/usr/bin:/bin", "SOLOIST_DIR": str(d)})


def test_a_young_build_waits_for_the_music_to_stop(tmp_path):
    assert "postponed" in run_with_soloist(tmp_path, built=20).stdout


def test_a_build_close_to_expiry_is_updated_even_while_music_plays(tmp_path):
    r = run_with_soloist(tmp_path, built=85)
    assert "postponed" not in r.stdout          # goes on to the (fake-less) download and fails there, fine here


def test_force_updates_even_while_music_plays(tmp_path):
    r = run_with_soloist(tmp_path, built=1, args=["--force"])
    assert "postponed" not in r.stdout
