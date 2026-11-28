"""Which build is installed, and did it change since the last start?

`jukebox-deploy` writes the build (short commit hash, or the given ref) to /opt/jukebox/VERSION. The service
remembers the build it ran last in `<data_dir>/build.txt`; a different build at the next start is an update.
"""

from __future__ import annotations

import os
import re
import urllib.request
from pathlib import Path

VERSION_FILE = "/opt/jukebox/VERSION"


def installed_build(path: str | os.PathLike | None = None) -> str:
    """Content of the VERSION file ("" if there is none, e.g. a development checkout)."""
    try:
        return Path(path or os.environ.get("JUKEBOX_VERSION_FILE", VERSION_FILE)).read_text().strip().splitlines()[0]
    except (OSError, IndexError):
        return ""


def check_update(data_dir: Path, build: str | None = None) -> tuple[str, str] | None:
    """(old, new) if the installed build differs from the one that ran last, else None. Remembers the build.
    The very first start (nothing remembered) and a box without VERSION file give None."""
    build = installed_build() if build is None else build
    if not build:
        return None
    state = Path(data_dir) / "build.txt"
    try:
        old = state.read_text().strip()
    except OSError:
        old = ""
    if old != build:
        try:
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(build + "\n")
        except OSError:
            return None
    return (old, build) if old and old != build else None


def resolve_ref(repo: str, ref: str, timeout: float = 4.0, opener=urllib.request.urlopen) -> str | None:
    """Full commit hash of `ref` (branch, tag or hash) in the GitHub repo `owner/name`, or None when it cannot be
    looked up (offline, rate limit, unknown ref). Blocks for at most `timeout` seconds, so call it off the main loop."""
    request = urllib.request.Request(f"https://api.github.com/repos/{repo}/commits/{ref}",
                                     headers={"Accept": "application/vnd.github.sha", "User-Agent": "jukebox"})
    try:
        with opener(request, timeout=timeout) as response:
            sha = response.read().decode("ascii", "replace").strip()
    except (OSError, ValueError):
        return None
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else None
