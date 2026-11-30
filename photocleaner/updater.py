"""Self-update from GitHub Releases.

On launch the app asks GitHub for the latest release. If it's newer, the
page shows a banner; one click downloads the right installer, swaps the app
in place and restarts it.

Mac:     downloads the .dmg for this Mac's chip, copies the app out of it
         over the running copy, then reopens it.
Windows: downloads the new .exe next to the running one, swaps them, and
         starts the new one.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__

LOG = logging.getLogger(__name__)
REPO = "TheSkelly/icloud-photo-cleaner"
API = f"https://api.github.com/repos/{REPO}/releases/latest"


def parse_version(v: str) -> tuple[int, ...]:
    parts = []
    for p in v.lstrip("vV").split("."):
        num = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(num) if num else 0)
    return tuple(parts)


def asset_name() -> str | None:
    if sys.platform == "darwin":
        arch = "apple-silicon" if platform.machine() == "arm64" else "intel"
        return f"iCloud-Photo-Cleaner-mac-{arch}.dmg"
    if sys.platform == "win32":
        return "iCloudPhotoCleaner.exe"
    return None


def running_from_dmg() -> bool:
    return (sys.platform == "darwin" and bool(getattr(sys, "frozen", False))
            and str(_current_mac_bundle()).startswith("/Volumes/"))


def can_self_update() -> bool:
    if not getattr(sys, "frozen", False) or asset_name() is None:
        return False
    if sys.platform == "darwin":
        bundle = _current_mac_bundle()
        # Running straight from the DMG (read-only) or a folder we can't write.
        if str(bundle).startswith("/Volumes/") or not os.access(bundle.parent, os.W_OK):
            return False
    return True


class Updater:
    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "current": __version__, "latest": None, "available": False,
            "can_install": can_self_update(), "status": "idle",
            "progress": 0, "error": None, "url": None,
            "from_dmg": running_from_dmg(), "checked_at": None, "check_error": None,
        }
        self._asset_url: str | None = None
        self._lock = threading.Lock()
        self._check_lock = threading.Lock()

    # ---- check ---------------------------------------------------------
    def check(self, fetch=None) -> dict[str, Any]:
        import time
        try:
            release = (fetch or _fetch_json)(API)
        except Exception as exc:  # noqa: BLE001 - offline is fine
            LOG.info("Update check failed: %s", exc)
            self.state["check_error"] = "Couldn't reach GitHub. Check your internet connection and try again."
            return self.state
        self.state["checked_at"] = time.time()
        self.state["check_error"] = None
        tag = release.get("tag_name") or ""
        self.state["latest"] = tag.lstrip("v")
        self.state["url"] = release.get("html_url")
        want = asset_name()
        for a in release.get("assets", []):
            if a.get("name") == want:
                self._asset_url = a.get("browser_download_url")
        newer = parse_version(tag) > parse_version(__version__)
        self.state["available"] = bool(newer)
        self.state["can_install"] = can_self_update() and bool(self._asset_url)
        return self.state

    def check_now(self, fetch=None, min_gap: float = 5.0) -> dict[str, Any]:
        """A check the person asked for. Clicks in quick succession share one
        request, so GitHub's rate limit isn't used up."""
        import time
        with self._check_lock:
            last = self.state.get("checked_at") or 0
            if time.time() - last >= min_gap or self.state.get("check_error"):
                self.check(fetch)
        return self.state

    def check_every(self, seconds: float) -> None:
        """Keep checking in the background while the app stays open."""
        import time
        while True:
            time.sleep(seconds)
            if self.state["status"] == "idle":
                with self._check_lock:
                    self.check()

    # ---- install -------------------------------------------------------
    def install(self) -> dict[str, Any]:
        with self._lock:
            if self.state["status"] in ("downloading", "installing"):
                return self.state
            if not (self.state["available"] and self.state["can_install"]):
                raise RuntimeError("No update to install.")
            self.state.update(status="downloading", progress=0, error=None)
        threading.Thread(target=self._install, daemon=True).start()
        return self.state

    def _install(self) -> None:
        try:
            tmp = Path(tempfile.mkdtemp(prefix="photocleaner-update-"))
            dest = tmp / (asset_name() or "update")
            _download(self._asset_url, dest, self._progress)
            self.state["status"] = "installing"
            if sys.platform == "darwin":
                _install_mac(dest)
            else:
                _install_windows(dest)
            self.state["status"] = "restarting"
            threading.Timer(1.5, lambda: os._exit(0)).start()
        except Exception as exc:  # noqa: BLE001
            LOG.exception("Update failed")
            self.state.update(status="error", error=str(exc))

    def _progress(self, done: int, total: int) -> None:
        self.state["progress"] = int(done * 100 / total) if total else 0


def _fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"iCloudPhotoCleaner/{__version__}",
    })
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def _download(url: str, dest: Path, progress) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": f"iCloudPhotoCleaner/{__version__}"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as fh:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 20):
            fh.write(chunk)
            done += len(chunk)
            progress(done, total)


def _current_mac_bundle() -> Path:
    # sys.executable = /Applications/iCloud Photo Cleaner.app/Contents/MacOS/iCloud Photo Cleaner
    return Path(sys.executable).resolve().parents[2]


def _install_mac(dmg: Path) -> None:
    bundle = _current_mac_bundle()
    mount = Path(tempfile.mkdtemp(prefix="photocleaner-mnt-"))
    subprocess.run(["hdiutil", "attach", "-nobrowse", "-quiet", "-mountpoint", str(mount), str(dmg)],
                   check=True)
    try:
        apps = list(mount.glob("*.app"))
        if not apps:
            raise RuntimeError("The update didn't contain an app.")
        staged = bundle.with_name(bundle.name + ".new")
        old = bundle.with_name(bundle.name + ".old")
        shutil.rmtree(staged, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
        subprocess.run(["ditto", str(apps[0]), str(staged)], check=True)
        bundle.rename(old)
        try:
            staged.rename(bundle)
        except OSError:
            old.rename(bundle)  # put the working copy back
            raise
    finally:
        subprocess.run(["hdiutil", "detach", "-quiet", str(mount)], check=False)
    # Reopen once this process has quit, then tidy up the old copy.
    script = (f'sleep 2; open "{bundle}"; sleep 5; rm -rf "{old}"')
    subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True)


def _install_windows(new_exe: Path) -> None:
    current = Path(sys.executable).resolve()
    old = current.with_suffix(".old.exe")
    if old.exists():
        old.unlink()
    current.rename(old)  # a running exe can be renamed, not overwritten
    try:
        shutil.copy2(new_exe, current)
    except OSError:
        old.rename(current)
        raise
    subprocess.Popen([str(current)], creationflags=0x00000008)  # DETACHED_PROCESS


def cleanup_previous() -> None:
    """Remove the leftover old copy from the last update (Windows)."""
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        old = Path(sys.executable).resolve().with_suffix(".old.exe")
        try:
            old.unlink(missing_ok=True)
        except OSError:
            pass
