"""Noticing a newer release on GitHub, and installing it when asked to."""

from __future__ import annotations

import hashlib
import logging
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from . import __version__

log = logging.getLogger(__name__)

REPO = "2kweef/OtherPOV"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
FILES = f"https://github.com/{REPO}/releases/download/"
SETUP = "OtherPOV-Setup.exe"
MOST = 1024 * 1024 * 1024
DAY_S = 24 * 3600
HOUR_S = 3600
TICK_S = 60


def number(text: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?", (text or "").strip())
    return tuple(int(p or 0) for p in m.groups()) if m else None


def installed_from() -> str:
    """The checksum of the installer this copy came from, if the app ran it.

    The installer writes it down when it finishes. Version numbers alone are
    not enough: a release labelled 0.3.2 holding an app that calls itself
    0.3.1 would be offered, installed, and offered again for ever.
    """
    if sys.platform != "win32":
        return ""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\OtherPOV") as key:
            return str(winreg.QueryValueEx(key, "Installer")[0])
    except OSError:
        return ""


class Updater:
    def __init__(self, folder: Path, *, http: httpx.Client | None = None,
                 launch: Callable[[Path, str], None] | None = None,
                 installed: Callable[[], str] = installed_from) -> None:
        self._installed = installed
        self.folder = folder
        self.version = ""           # a newer version, when there is one
        self.page = ""
        self.state = ""             # "" | checking | downloading | installing | failed
        self.message = ""
        self.percent = 0
        self.quiet = False
        self.on_quit: Callable[[], None] = lambda: None
        self._file: dict[str, Any] | None = None
        self._http = http or httpx.Client(
            timeout=30, follow_redirects=True, headers={"User-Agent": f"OtherPOV/{__version__}"})
        self._launch = launch
        self._lock = threading.Lock()

    @property
    def can_install(self) -> bool:
        return self._file is not None and (self._launch is not None or (
            sys.platform == "win32" and bool(getattr(sys, "frozen", False))))

    def public(self) -> dict[str, Any]:
        return {"version": self.version, "page": self.page, "state": self.state, "message": self.message,
                "percent": self.percent, "can_install": self.can_install}

    @property
    def file(self) -> str:
        """Which installer is on offer, by its checksum."""
        return self._file["sha256"] if self._file else ""

    def watch(self, wanted: Callable[[], bool], stopped: threading.Event,
              ready: Callable[[], bool] = lambda: False) -> None:
        """Look shortly after starting, then once a day. Install when `ready` says so."""
        wait, due = 15.0, 0.0
        while not stopped.wait(wait):
            wait = TICK_S
            if time.monotonic() >= due and wanted():
                due = time.monotonic() + (DAY_S if self.check() else HOUR_S)
            if self.version and self.state == "" and self.can_install and ready():
                self.install(quiet=True)

    def check(self) -> bool:
        """Look for a newer release. False when GitHub couldn't be asked."""
        if self.state in ("downloading", "installing"):
            return True
        try:
            resp = self._http.get(LATEST, headers={"Accept": "application/vnd.github+json"})
            if resp.status_code == 404:     # nothing has been released yet
                self.version, self._file, self.state = "", None, ""
                return True
            resp.raise_for_status()
            release = resp.json()
            newest, ours = number(release["tag_name"]), number(__version__)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            log.info("could not check for updates: %s", exc)
            return False
        self.state = self.message = ""
        if newest is None or ours is None or newest <= ours:
            self.version, self._file = "", None
            return True
        self.version = ".".join(map(str, newest))
        self.page = f"https://github.com/{REPO}/releases/latest"
        self._file = None
        for asset in release.get("assets") or []:
            url, digest = str(asset.get("browser_download_url") or ""), str(asset.get("digest") or "")
            # Without a checksum to hold it to, a download is not run.
            if (asset.get("name") == SETUP and url.startswith(FILES)
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
                self._file = {"url": url, "sha256": digest[7:]}
        if self._file is not None and self._file["sha256"] == self._installed():
            self.version, self._file = "", None     # this is the one already running
        return True

    def install(self, quiet: bool = False) -> bool:
        """Download, check, run the installer, and make way for it.

        A quiet one shows nothing, and the new version starts in the tray.
        """
        with self._lock:
            if not self.can_install or self.state in ("downloading", "installing"):
                return False
            self.state, self.percent, self.message, self.quiet = "downloading", 0, "", quiet
        threading.Thread(target=self._install, daemon=True, name="update").start()
        return True

    def _install(self) -> None:
        assert self._file is not None
        self.folder.mkdir(parents=True, exist_ok=True)
        part, done = self.folder / (SETUP + ".part"), self.folder / SETUP
        try:
            seen, size = hashlib.sha256(), 0
            with self._http.stream("GET", self._file["url"]) as resp, part.open("wb") as out:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                for chunk in resp.iter_bytes(256 * 1024):
                    size += len(chunk)
                    if size > MOST:
                        raise ValueError("too big")
                    seen.update(chunk)
                    out.write(chunk)
                    if total:
                        self.percent = min(99, size * 100 // total)
            if seen.hexdigest() != self._file["sha256"]:
                raise ValueError("checksum")
            part.replace(done)
            self.state, self.percent = "installing", 100
            if self._launch is not None:
                self._launch(done, self._file["sha256"])
            else:
                _run(done, self._file["sha256"], self.quiet)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            log.warning("update failed: %s", exc)
            part.unlink(missing_ok=True)
            self.state = "failed"
            self.message = ("The download didn't match GitHub's checksum, so it wasn't installed."
                            if str(exc) == "checksum" else "The update didn't download. Try again in a moment.")
            return
        self.on_quit()


def command(setup: Path, sha256: str, quiet: bool) -> list[str]:
    how = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/open=--hidden"] if quiet else ["/SILENT"]
    return [str(setup), *how, "/NORESTART", f"/sha={sha256}"]


def _run(setup: Path, sha256: str, quiet: bool = False) -> None:
    subprocess.Popen(command(setup, sha256, quiet), close_fds=True,
                     creationflags=0x00000008 | 0x00000200)     # on its own, so it outlives us
