"""The app's own small server: the page, the settings, and the relay.

The page always talks to this, on localhost, whether the scanner is on this PC
or on another machine. That matters for more than tidiness: Twitch's player
only embeds on an https page or on localhost, so relaying is what lets a home
server work without a certificate.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from base64 import b64decode
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

from clipsvalorant import web

from . import __version__, autostart, checks, povs
from .chat import Chat, NoChat
from .clips import Clips, clean_name
from .engine import Engine
from .library import Gone, Library
from .settings import LOCAL, SECRETS, Settings, clean_account, clean_url
from .updates import Updater

log = logging.getLogger(__name__)

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
UI = ROOT / "otherpov" / "ui"
PORT = 47613
MAX_BODY = 64 * 1024
MAX_REPLY = 64 * 1024 * 1024
MAX_IMPORT = 4 * 1024 * 1024 * 1024
IMPORT = re.compile(r"^/app/import/((?:[a-z0-9][a-z0-9_-]{0,80}\.db)|lookback\.sqlite)$")

READS = {"/api/state": (), "/api/clips": ("key",), "/api/job": ("ticket",), "/api/queue": ()}
RANK_ICON = re.compile(r"^/icon/rank/(\d{1,2})\.png$")
RANKS = "https://media.valorant-api.com/competitivetiers/03621f52-342b-cf4e-4f86-9350a49c6d04/{}/largeicon.png"
ICON = re.compile(r"^/api/icon/(map|mapsplash|agent)/[0-9a-fA-F-]{8,40}\.png$")

CLIP_ID = re.compile(r"^[0-9a-f]{32}$")
# Nobody can guess one of these, so knowing it is enough to fetch the file.
CLIP_FILE = re.compile(r"^/app/clip/([0-9a-f]{32})\.mp4$")
SAVED_FILE = re.compile(r"^/app/saved/([0-9a-f]{32})\.(mp4|jpg)$")
LOCAL_FILE = re.compile(r"^/app/local/([0-9a-f]{32})\.(mp4|jpg)$")
# What a page on a server may post. Everything else belongs to the Windows app.
WEB_POSTS = ("/app/settings", "/app/test/pc", "/app/ask", "/app/clip", "/app/mine", "/api/search", "/api/cancel",
             "/app/saved/rename", "/app/saved/delete", "/app/saved/vertical", "/app/saved/montage")

CSP = "; ".join((
    "default-src 'none'",
    "script-src 'self' https://embed.twitch.tv https://player.twitch.tv",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self'",
    "img-src 'self' data: https://static-cdn.jtvnw.net",
    "media-src 'self'",
    "connect-src 'self'",
    "frame-src https://player.twitch.tv https://embed.twitch.tv",
    "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
))


class Problem(Exception):
    """Something to tell the person, in a sentence."""

    def __init__(self, message: str, code: int = 400, kind: str = "") -> None:
        super().__init__(message)
        self.code, self.kind = code, kind


def downloads() -> Path:
    """This person's Downloads folder, wherever they keep it."""
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                value = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")[0]
                return Path(winreg.ExpandEnvironmentStrings(value))
        except OSError:
            pass
    return Path.home() / "Downloads"


class Door:
    """Letting browsers in to a server: one password, then a cookie.

    The cookie is signed with the password, so nothing has to be stored and
    changing the password logs everybody out.
    """

    COOKIE, DAYS, TRIES, WINDOW_S = "otherpov", 90, 10, 300

    def __init__(self, password: str) -> None:
        self.password = password
        self.page_token = self._sign("page")
        self._missed: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _sign(self, text: str) -> str:
        return hmac.new(self.password.encode(), f"otherpov {text}".encode(), hashlib.sha256).hexdigest()

    def right(self, given: str) -> bool:
        return secrets.compare_digest(given.encode(), self.password.encode())

    def open(self, given: str, who: str = "", *, https: bool = False) -> str:
        """The cookie, for the right password. Guessing is slowed for each address."""
        with self._lock:
            now = time.time()
            self._missed = {w: kept for w, times in self._missed.items()
                            if (kept := [t for t in times if now - t < self.WINDOW_S])}
            if len(self._missed.get(who, ())) >= self.TRIES or len(self._missed) > 2000:
                raise Problem("Too many wrong passwords. Wait 5 minutes and try again.", 429)
            if not self.right(given):
                self._missed.setdefault(who, []).append(now)
                raise Problem("That's not the password.", 401)
        until = int(now + self.DAYS * 86400)
        return (f"{self.COOKIE}={until}.{self._sign(f'until {until}')}; Path=/; HttpOnly; SameSite=Strict; "
                f"Max-Age={self.DAYS * 86400}" + ("; Secure" if https else ""))

    def knows(self, header: str) -> bool:
        for part in header.split(";"):
            name, _, value = part.strip().partition("=")
            until, _, mark = value.partition(".")
            if name == self.COOKIE and until.isascii() and until.isdigit() and len(until) < 12 and int(until) > time.time():
                return secrets.compare_digest(mark.encode(), self._sign(f"until {until}").encode())
        return False


REST_S = 30 * 60            # the longest an update waits for things to finish
WATCHING_S = 60             # a clip that was being sent this lately is still being watched
LEFT_S = 86400              # and how old a note of unfinished work may be


class App:
    """The running app: its settings and whichever scanner it is using."""

    def __init__(self, settings: Settings, *, notify: Callable[[str, str], None] | None = None,
                 runner: Callable[..., None] | None = None) -> None:
        self.settings = settings
        self.token = secrets.token_urlsafe(24)
        self.notify = notify or (lambda *_: None)
        self.on_show: Callable[[], None] = lambda: None
        self.engine: Engine | None = None
        self._runner = runner
        self._lock = threading.RLock()
        self._http = httpx.Client(timeout=httpx.Timeout(60, connect=6))
        self.out_of_sight: Callable[[], bool] = lambda: False      # is the window closed to the tray?
        self.updater = Updater(settings.folder / "updates")
        self.chat = Chat()
        self.library = Library(settings.folder / "saved")
        self._stopped = threading.Event()
        self.resting = False                # finishing things off before an update
        self.sent_at = 0.0                  # when a piece of a clip last went out
        left = self._left()
        clips = [c for c in left.get("clips") or () if isinstance(c, dict) and CLIP_ID.match(str(c.get("id"))) and c.get("how")]
        self.clips = Clips(settings.folder / "clips", self.library, self.chat,
                           threads=lambda: 2 if settings["light_cpu"] else 0, left=clips)
        self._saved: Path | None = None
        self.moving: dict[str, Any] = {}    # taking everything to a server
        self.notices: Any = ()              # on a server: news for the app to show
        self.restart()
        if left and self.engine is not None:
            try:
                self.engine.resume(left.get("engine") or {})
            except Exception:       # never a reason not to start
                log.exception("couldn't carry on from before the restart")

    # -- stopping for an update, and carrying on after it

    def _left(self) -> dict[str, Any]:
        """What the last run was in the middle of.

        The note outlives the first few minutes, in case this version doesn't
        get through them and the one before has to take over.
        """
        file = self.settings.folder / "resume.json"
        try:
            left = json.loads(file.read_text(encoding="utf-8"))
            left["tries"] = int(left.get("tries", 0)) + 1
            if left["tries"] > 8 or not 0 <= time.time() - left["at"] < LEFT_S:
                raise ValueError("too old, or tried already")
            self._write_left(left)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            log.info("not carrying on from before: %s", exc)
            file.unlink(missing_ok=True)
            return {}

        def settled() -> None:
            if not self._stopped.wait(180):
                file.unlink(missing_ok=True)
        threading.Thread(target=settled, daemon=True, name="settled").start()
        return left

    def _write_left(self, left: dict[str, Any]) -> None:
        file = self.settings.folder / "resume.json"
        part = file.with_suffix(".part")
        part.write_text(json.dumps(left), encoding="utf-8")
        part.replace(file)

    def remember(self) -> None:
        """Write down what's under way. The next run picks it up."""
        engine = self.engine
        try:
            self._write_left({"at": int(time.time()), "clips": self.clips.remember(),
                              "engine": engine.remember() if engine else {}})
        except Exception:
            log.exception("couldn't write down what was under way")

    def rest(self, limit: float = REST_S, tick: float = 1.0) -> None:
        """Let what can't be stopped finish, and stop the rest where it can be picked up."""
        self.resting = True
        if self.engine is not None:
            self.engine.rest()
        log.info("getting ready to update")
        said, quiet, until = "", 0, time.time() + limit
        while time.time() < until and not self._stopped.wait(tick):
            doing = self.updating
            quiet = quiet + 1 if doing == "Updating now" else 0
            if quiet >= 2:          # twice, so as not to catch it between two things
                break
            if doing != said:
                said = doing
                log.info("%s", doing)
        else:
            log.info("not waiting any longer: what was left starts again after the update")

    @property
    def updating(self) -> str:
        """What an update is waiting for, in words, or nothing."""
        engine = self.engine
        if not self.resting:
            return ""
        if self.clips.busy:
            return "Updating once a clip has been made"
        if engine is not None and engine.asked.get("state") == "running":
            return "Updating after this streamer check"
        if engine is not None and engine.scanning():
            return "Updating after this match"
        if engine is not None and not engine.idle():
            return "Updating after this round of live streams" if engine.recorder.busy else "Updating after the streams being checked"
        if time.time() - self.sent_at < WATCHING_S:
            return "Updating once nobody is watching a clip"
        return "Updating now"

    def restart(self) -> None:
        """Bring the scanner in line with the settings."""
        with self._lock:
            old, self.engine = self.engine, None
            if old is not None:
                old.stop()
            if self.settings["mode"] == "pc" and self.settings.ready:
                self.engine = Engine(self.settings, self.notify, self._runner)
                if self.resting:
                    self.engine.rest()

    @property
    def remote(self) -> bool:
        return self.settings["mode"] == "server"

    def watch_server(self) -> None:
        """Show here what a server has found, since it has nobody to tell."""
        def look() -> None:
            last = time.time_ns()
            while not self._stopped.wait(60):
                if not (self.remote and self.settings["notify"]):
                    continue
                try:
                    news = self._remote_status().get("notices") or []
                except Problem:
                    continue
                for item in news:
                    if item["id"] > last:
                        last = item["id"]
                        self.notify(str(item["title"]), str(item["text"]))
        threading.Thread(target=look, daemon=True, name="server-news").start()

    def watch_for_updates(self) -> None:
        threading.Thread(target=self.updater.watch, daemon=True, name="updates",
                         args=(lambda: self.settings["check_updates"] or self.settings["auto_update"],
                               self._stopped, self.update_now)).start()

    def update_now(self) -> bool:
        """Whether to install the update on offer unasked. Each is tried once."""
        up, engine = self.updater, self.engine
        if (not self.settings["auto_update"] or not self.out_of_sight() or up.version == self.settings["skip_version"]
                or up.file == self.settings["auto_tried"] or self.moving.get("state") == "running" or self.clips.busy
                or (engine is not None and (engine.scanning() or engine.asked.get("state") == "running"))):
            return False
        self.settings.update(auto_tried=up.file)
        return True

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            if self.engine is not None:
                self.engine.stop()
                self.engine = None

    def target(self) -> tuple[str, str]:
        if self.settings["mode"] == "server" and self.settings["server_url"]:
            return self.settings["server_url"], self.settings.secrets.get("server_password")
        engine = self.engine
        if engine is not None:
            return engine.url, engine.password
        raise Problem("Finish setting up first.", 409, "setup")

    def relay(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, bytes]:
        url, password = self.target()
        remote = self.settings["mode"] == "server"
        try:
            with self._http.stream(method, url + path, json=body, headers={"X-OtherPOV": "app"},
                                   auth=("otherpov", password)) as resp:
                chunks, size = [], 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > MAX_REPLY:
                        raise Problem("The server sent more than the app will read.", 502)
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            log.info("relay %s failed: %s", path, exc)
            raise Problem(
                "Can't reach your server. Check it's on and you're on the same network."
                if remote else "The scanner stopped answering. Restart OtherPOV.",
                502, "offline") from None
        if resp.status_code == 401:
            raise Problem("Your server rejected the password. Update it in Settings.", 502, "password")
        if 300 <= resp.status_code < 400:
            raise Problem("Your server redirected to another address. Use its final address in Settings.", 502, "offline")
        return resp.status_code, b"".join(chunks)

    def _remote_json(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        code, raw = self.relay(method, path, body)
        try:
            got = json.loads(raw)
        except ValueError:
            got = None
        if code == 404 or not isinstance(got, dict):
            raise Problem("Your server is running an older version. Update it, then try again.", 502, "offline")
        if code >= 400:
            raise Problem(str(got.get("error") or "The server had a problem."), code, str(got.get("kind") or ""))
        return got

    def _remote_status(self) -> dict[str, Any]:
        return self._remote_json("GET", "/app/status")

    def status(self) -> dict[str, Any]:
        """Everything the page draws. With a server, its half comes from there."""
        mine = self._own_status()
        if not self.remote:
            return mine
        return self._merged(mine, None)

    def _merged(self, mine: dict[str, Any], theirs: dict[str, Any] | None) -> dict[str, Any]:
        mine["movable"] = bool(self.settings["accounts"] and self.settings.secrets.get("henrik_key"))
        try:
            theirs = theirs or self._remote_status()
        except Problem as exc:
            mine["offline"] = str(exc)
            return mine
        out = {**theirs, **{k: mine[k] for k in ("version", "update", "autostart", "can_autostart", "movable", "moving")}}
        out["server_version"] = theirs.get("version", "")
        out["settings"] = {**theirs["settings"], **{k: mine["settings"][k] for k in LOCAL}}
        out["settings"]["saved"] = {**theirs["settings"]["saved"],
                                    "server_password": mine["settings"]["saved"]["server_password"]}
        return out

    def _own_status(self) -> dict[str, Any]:
        engine = self.engine
        return {
            "moving": self.moving,
            "updating": self.updating,
            "notices": list(self.notices),
            "version": __version__,
            "update": self.updater.public(),
            "settings": self.settings.public(),
            "autostart": autostart.enabled(),
            "can_autostart": autostart.available(),
            "next_scan": engine.upcoming() if engine else None,
            "streams": engine.recorder.streams if engine else 0,
            "looking": engine.looking if engine else "",
            "looking_for": engine.looking_for if engine else "",
            "looked": engine.looked if engine else {},
            "asked": engine.asked if engine else {},
        }

    def log(self) -> str:
        """The end of the log, for sending to somebody who can read it."""
        if self.remote:
            return str(self._remote_json("GET", "/app/log").get("text") or "")
        file = self.settings.folder / "otherpov.log"
        try:
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        text = "\n".join([f"OtherPOV {__version__}", *[x[:400] for x in lines if "HTTP Request" not in x][-250:]])
        for name in SECRETS:
            if secret := self.settings.secrets.get(name):
                text = text.replace(secret, "[hidden]")
        return text

    # -- what the page may ask for

    def save(self, body: dict[str, Any]) -> dict[str, Any]:
        # Choosing where to scan is always about this PC. Otherwise each
        # setting goes to whichever side it belongs to.
        if self.remote and "mode" not in body:
            here = {k: v for k, v in body.items() if k in LOCAL or k in ("server_password", "autostart")}
            there = {k: v for k, v in body.items() if k not in here}
            theirs = self._remote_json("POST", "/app/settings", there) if there else None
            if here:
                self._save_here(here)
            return self._merged(self._own_status(), theirs)
        self._save_here(body)
        return self.status()

    def _save_here(self, body: dict[str, Any]) -> None:
        with self._lock:
            before = self._scanner_shape()
            self.settings.apply(body)
            if "autostart" in body and autostart.available():
                autostart.set_enabled(bool(body["autostart"]))
            if self._scanner_shape() != before:
                self.restart()

    # -- taking everything to a server

    def move(self) -> dict[str, Any]:
        """Send this PC's keys, matches and search progress to a new server."""
        if not self.remote:
            raise Problem("Connect to your server first.")
        if self._remote_status()["settings"]["ready"]:
            raise Problem("Your server is already set up, so nothing was sent.", 409)
        if self.moving.get("state") == "running":
            raise Problem("Already moving.", 409)
        self.moving = {"state": "running", "text": "Starting"}
        threading.Thread(target=self._move, daemon=True, name="move").start()
        return self.status()

    def _move(self) -> None:
        try:
            data = self.settings.folder / "data"
            files = [*sorted(data.glob("*.db")), data / "scoreboards" / "lookback.sqlite"]
            files = [f for f in files if f.is_file() and IMPORT.match(f"/app/import/{f.name}")]
            for n, file in enumerate(files, 1):
                self.moving = {"state": "running", "text": f"Sending your matches, {n} of {len(files)}"}
                self._send_file(file)
            self.moving = {"state": "running", "text": "Sending your settings and keys"}
            keep = ("accounts", "twitch_id", "queue", "days", "every_hours", "record", "older",
                    "not_searched", "search_first", "one_at_a_time", "light_cpu")
            body = {k: self.settings[k] for k in keep}
            body.update({k: self.settings.secrets.get(k) for k in ("henrik_key", "twitch_secret")})
            self._remote_json("POST", "/app/settings", body)
            self.moving = {"state": "done", "text": "Moved"}
        except Problem as exc:
            self.moving = {"state": "failed", "text": str(exc)}
        except Exception:
            log.exception("moving to the server failed")
            self.moving = {"state": "failed", "text": "Something went wrong. Nothing on this PC was changed."}

    def _send_file(self, file: Path) -> None:
        """A database, copied first so what is sent is whole."""
        url, password = self.target()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp) / file.name
            source, dest = sqlite3.connect(file), sqlite3.connect(copy)
            try:
                source.backup(dest)
                dest.execute("PRAGMA journal_mode = DELETE")
            finally:
                dest.close()
                source.close()

            def pieces() -> Iterator[bytes]:
                with copy.open("rb") as f:
                    while piece := f.read(256 * 1024):
                        yield piece
            try:
                resp = self._http.put(f"{url}/app/import/{file.name}", content=pieces(), auth=("otherpov", password),
                                      headers={"X-OtherPOV": "app", "Content-Length": str(copy.stat().st_size)},
                                      timeout=httpx.Timeout(300, connect=6))
            except httpx.HTTPError:
                raise Problem("Lost the connection to your server. Try again.", 502) from None
            if resp.status_code != 200:
                raise Problem(f"Your server wouldn't take {file.name} (error {resp.status_code}).", 502)

    def receive(self, name: str, length: int, read: Callable[[int], bytes]) -> None:
        """The server's end of that. Only while it holds nothing of its own."""
        if self.settings.ready:
            raise Problem("This server is already set up.", 409)
        if not 0 < length <= MAX_IMPORT:
            raise Problem("too large", 413)
        folder = self.settings.folder / "data"
        if name == "lookback.sqlite":
            folder = folder / "scoreboards"
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / f"{name}.part"
        try:
            with part.open("wb") as f:
                while length:
                    piece = read(min(length, 256 * 1024))
                    if not piece:
                        raise Problem("the connection dropped", 400)
                    f.write(piece)
                    length -= len(piece)
            with part.open("rb") as f:
                if f.read(16) != b"SQLite format 3\x00":
                    raise Problem("not a database", 400)
            for tail in ("-wal", "-shm"):
                (folder / (name + tail)).unlink(missing_ok=True)
            part.replace(folder / name)
        finally:
            part.unlink(missing_ok=True)

    def _scanner_shape(self) -> tuple[Any, ...]:
        """Everything a running scanner was built from."""
        s = self.settings
        return (
            s["mode"], json.dumps(s["accounts"][:1]), s["twitch_id"], s["light_cpu"],
            s.secrets.get("henrik_key"), s.secrets.get("twitch_secret"), s.ready,
        )

    def test_pc(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.remote and not body.pop("here", False):
            return self._remote_json("POST", "/app/test/pc", body)      # its keys are over there
        acct = clean_account(body)
        get = self.settings.secrets.get
        out = {
            "henrik": checks.henrik(
                str(body.get("henrik_key") or "").strip() or get("henrik_key"), acct["riot_id"]),
            "twitch": checks.twitch(
                str(body.get("twitch_id") or "").strip() or self.settings["twitch_id"],
                str(body.get("twitch_secret") or "").strip() or get("twitch_secret")),
        }
        out["ok"] = out["henrik"]["ok"] and out["twitch"]["ok"]
        return out

    def test_server(self, body: dict[str, Any]) -> dict[str, Any]:
        url = clean_url(str(body.get("server_url") or ""))
        password = str(body.get("server_password") or "").strip()
        # The saved password only ever goes back to the server it was saved for.
        if not password and url == self.settings["server_url"]:
            password = self.settings.secrets.get("server_password")
        return checks.server(url, password)

    def say_so(self, body: dict[str, Any]) -> dict[str, Any]:
        """The user settles whether an uncertain stream is of their match."""
        if self.remote:
            self._remote_json("POST", "/app/mine", {k: body.get(k) for k in ("key", "id", "yes")})
            return self.status()
        if self.engine is None:
            raise Problem("Finish setting up first.", 409, "setup")
        path = web.path_for_key(self.engine.state.data_dir, str(body.get("key") or ""))
        match_id, _, login = str(body.get("id") or "").rpartition(":")
        yes = body.get("yes") is True
        if path is None or not povs.say_so(path, match_id, login, yes):
            raise Problem("That stream isn't in your list any more.", 409)
        if yes:
            try:
                self.engine.ask(login)      # to find where the match starts in it
            except RuntimeError:
                pass                        # the search gets to it later
        return self.status()

    # -- clips to keep

    def clip(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.remote:
            return self._remote_json("POST", "/app/clip", body)
        try:
            start, end = float(body.get("start")), float(body.get("end"))
        except (TypeError, ValueError):
            raise ValueError("Pick a start and an end.") from None
        about = body.get("about") if isinstance(body.get("about"), dict) else {}
        return self.clips.ask(str(body.get("vod") or ""), start, end, str(body.get("name") or ""),
                              body.get("keep") is True, about)

    def clip_state(self, job_id: str) -> dict[str, Any]:
        if not CLIP_ID.match(job_id):
            raise Problem("no such clip", 404)
        if self.remote:
            return self._remote_json("GET", f"/app/clip?id={job_id}")
        job = self.clips.get(job_id)
        if job is None:
            raise Problem("That clip has been cleared away. Make it again.", 410)
        return job

    def save_clip(self, clip_id: str, saved: bool = False) -> dict[str, Any]:
        """Put a clip in this PC's Downloads: one just made, or one from the library."""
        if saved:
            if not CLIP_ID.match(clip_id):
                raise Problem("no such clip", 404)
            job = {"name": next((c["name"] for c in self.saved()["clips"] if c["id"] == clip_id), "OtherPOV clip.mp4")}
        else:
            job = self.clip_state(clip_id)
            if job["state"] != "done":
                raise Problem("That clip isn't ready yet.", 409)
        folder = downloads() / "OtherPOV"
        folder.mkdir(parents=True, exist_ok=True)
        name = clean_name(str(job["name"]).removesuffix(".mp4"))
        dest, n = folder / f"{name}.mp4", 2
        while dest.exists():
            dest, n = folder / f"{name} ({n}).mp4", n + 1
        part = dest.with_suffix(".part")
        try:
            if self.remote:
                url, password = self.target()
                with self._http.stream("GET", f"{url}/app/{'saved' if saved else 'clip'}/{clip_id}.mp4", auth=("otherpov", password),
                                       headers={"X-OtherPOV": "app"}) as resp:
                    if resp.status_code != 200:
                        raise Problem("Your server didn't send the clip. Make it again.", 502)
                    with part.open("wb") as f:
                        for piece in resp.iter_bytes(256 * 1024):
                            f.write(piece)
            else:
                found = (self.library.path(clip_id), "") if saved else self.clips.file(clip_id)
                if found is None:
                    raise Problem("That clip has been cleared away. Make it again.", 410)
                shutil.copyfile(found[0], part)
            part.replace(dest)
        except httpx.HTTPError:
            raise Problem("Lost the connection to your server. Try again.", 502) from None
        finally:
            part.unlink(missing_ok=True)
        self._saved = dest
        return {"name": dest.name, "can_show": sys.platform == "win32"}

    def show_clip(self, key: str = "") -> None:
        path = self._local_files().get(key) if key else self._saved
        if path is not None and path.exists() and sys.platform == "win32":
            subprocess.Popen(f'explorer /select,"{path}"')

    # -- clips kept in the app

    def saved(self) -> dict[str, Any]:
        """The library belonging to whatever does the scanning."""
        return self._remote_json("GET", "/app/saved") if self.remote else self.library.public()

    def saved_chat(self, clip_id: str) -> dict[str, Any]:
        if not CLIP_ID.match(clip_id):
            raise Problem("no such clip", 404)
        if self.remote:
            return self._remote_json("GET", f"/app/saved/chat?id={clip_id}")
        return {"messages": self.library.chat(clip_id)}

    def saved_change(self, what: str, body: dict[str, Any]) -> dict[str, Any]:
        if self.remote:
            return self._remote_json("POST", f"/app/saved/{what}", body)
        clip_id, keep = str(body.get("id") or ""), body.get("keep") is not False
        if what == "vertical":
            return self.clips.vertical(clip_id, body.get("box"), keep)
        if what == "montage":
            return self.clips.montage(body.get("ids"), str(body.get("name") or ""), keep)
        if what == "rename":
            self.library.rename(clip_id, clean_name(str(body.get("name") or "").removesuffix(".mp4")) + ".mp4")
        else:
            self.library.delete(clip_id)
        return self.library.public()

    def old_chat(self, vod: str, start: str, end: str) -> dict[str, Any]:
        if self.remote:
            return self._remote_json("GET", "/app/chat?" + urlencode({"vod": vod, "from": start, "to": end}))
        try:
            return {"messages": self.chat.between(vod, float(start), float(end))}
        except NoChat as exc:
            raise Problem(str(exc), 503, "chat") from None

    def _local_files(self) -> dict[str, Path]:
        """Clips on this PC, by a name for each that only this app can work out."""
        found = list((downloads() / "OtherPOV").glob("*.mp4"))
        if self.remote:             # and any kept here before there was a server
            found += [self.library.path(c["id"]) for c in self.library.public()["clips"]]
        return {hmac.new(self.token.encode(), str(p).encode(), hashlib.sha256).hexdigest()[:32]: p for p in found}

    def local(self) -> dict[str, Any]:
        clips = []
        for key, path in self._local_files().items():
            try:
                facts = path.stat()
            except OSError:
                continue
            kept = self.library.get(path.stem) if path.parent == self.library.folder else {}
            clips.append({"id": key, "name": kept.get("name") or path.name, "size": facts.st_size, "made": int(facts.st_mtime)})
        return {"clips": sorted(clips, key=lambda c: -c["made"])[:300], "can_show": sys.platform == "win32"}

    def rank_icon(self, tier: int) -> bytes:
        """One of Riot's rank icons, fetched once and then kept."""
        if tier not in (0, *range(3, 28)):
            raise Problem("no such rank", 404)
        file = self.settings.folder / "icons" / f"rank-{tier}.png"
        if file.exists():
            return file.read_bytes()
        try:
            resp = self._http.get(RANKS.format(tier))
        except httpx.HTTPError:
            raise Problem("no artwork", 404) from None
        if resp.status_code != 200 or not resp.content.startswith(b"\x89PNG"):
            raise Problem("no artwork", 404)
        file.parent.mkdir(parents=True, exist_ok=True)
        part = file.with_name(f"{file.name}.{threading.get_ident()}")
        part.write_bytes(resp.content)
        part.replace(file)
        return resp.content

    def search(self, body: dict[str, Any]) -> tuple[int, bytes]:
        acct = clean_account(body)
        if self.remote:
            return self.relay("POST", "/api/search", acct)
        if self.resting:
            raise Problem("OtherPOV is about to update. Try again in a few minutes.", 503)
        queue = self.settings["queue"]
        code, reply = self.relay("POST", "/api/search", {
            "riot_id": acct["riot_id"], "region": acct["region"],
            "mode": queue, "days": self.settings["days"], "fetch": 250, "watch": True,
        })
        if code == 202 and self.engine is not None:
            # Counts as this account's scan, so the timer doesn't repeat it.
            self.settings.mark_scanned(acct["riot_id"], time.time())
        return code, reply

    def job(self, route: str, ticket: str) -> tuple[int, Any]:
        """How a scan is getting on. One put off for an update isn't over."""
        paused = self.engine.paused(ticket) if self.engine is not None else None
        return (200, paused) if paused else self.relay("GET", route)


def _picture(route: str) -> bool:
    """What a page fetches without its token: pictures, and finished clips."""
    return any(kind.match(route) for kind in (ICON, RANK_ICON, CLIP_FILE, SAVED_FILE, LOCAL_FILE))


def make_handler(app: App, port: Callable[[], int], *, password: str = "") -> type[BaseHTTPRequestHandler]:
    """The app's own page and relay, or with a password, a server for the app."""
    door = Door(password) if password else None
    class Handler(BaseHTTPRequestHandler):
        server_version = "OtherPOV"
        sys_version = ""
        protocol_version = "HTTP/1.1"
        _cookie = ""

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug(fmt, *args)

        def handle_one_request(self) -> None:
            try:
                super().handle_one_request()
            except ConnectionError:         # a video player skips by hanging up
                self.close_connection = True

        def _send(self, code: int, body: bytes, kind: str, cache: str = "no-store") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            if password:
                self.send_header("Referrer-Policy", "no-referrer")
            if self._cookie:
                self.send_header("Set-Cookie", self._cookie)
                self._cookie = ""
            if self.close_connection:
                # Said out loud, or the next request is sent down a dead line.
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path: Path, name: str, *, kind: str = "video/mp4", attach: bool = True) -> None:
            """A file, or the part of it asked for. Phones won't play a film any other way."""
            try:
                f = path.open("rb")
            except OSError:
                raise Problem("That clip has been deleted.", 410) from None
            with f:
                size = os.fstat(f.fileno()).st_size
                start, end, code = 0, size - 1, 200
                m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
                if m and (m[1] or m[2]):
                    code = 206
                    if m[1]:
                        start, end = int(m[1]), min(int(m[2] or end), end)
                    else:
                        start = max(0, size - int(m[2]))
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Accept-Ranges", "bytes")
                if code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                if attach:
                    self.send_header("Content-Disposition", f"attachment; filename=\"clip.mp4\"; filename*=UTF-8''{quote(name)}")
                self.send_header("Cache-Control", "no-store" if attach else "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                f.seek(start)
                left = end - start + 1
                while left > 0 and (piece := f.read(min(left, 256 * 1024))):
                    self.wfile.write(piece)
                    left -= len(piece)
                    app.sent_at = time.time()

        def _pass_on(self, route: str) -> None:
            """The same, from the server, as it arrives."""
            url, given = app.target()
            headers = {"X-OtherPOV": "app"}
            if self.headers.get("Range"):
                headers["Range"] = self.headers["Range"]
            sent = False
            try:
                with app._http.stream("GET", url + route, auth=("otherpov", given), headers=headers) as resp:
                    if resp.status_code not in (200, 206, 416):
                        raise Problem("That clip has been deleted.", 410)
                    self.send_response(resp.status_code)
                    for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Cache-Control"):
                        if resp.headers.get(name):
                            self.send_header(name, resp.headers[name])
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    sent = True
                    for piece in resp.iter_raw(256 * 1024):
                        self.wfile.write(piece)
            except httpx.HTTPError:
                if not sent:
                    raise Problem("Lost the connection to your server. Try again.", 502) from None
                self.close_connection = True

        def _json(self, payload: Any, code: int = 200) -> None:
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self._send(code, raw, "application/json; charset=utf-8")

        def _allowed(self, *, token: bool) -> bool:
            """Only this page may use this server.

            The Host check stops a website that has pointed its own name at
            127.0.0.1; the token stops one that simply posts here.
            """
            if password:
                return True             # settled already, in `_known`
            if self.headers.get("Host") not in (f"localhost:{port()}", f"127.0.0.1:{port()}"):
                return False
            if not token:
                return True
            return secrets.compare_digest(self.headers.get("X-OtherPOV", ""), app.token)

        def _known(self) -> bool:
            """On a server: the app with the password, or a page that logged in.

            A browser that remembers the password would send it for any site
            that asked. No site can add this header without being refused.
            """
            if door.knows(self.headers.get("Cookie", "")):
                route = urlsplit(self.path).path
                return (self.command == "GET" and (route == "/" or _picture(route))
                        or secrets.compare_digest(self.headers.get("X-OtherPOV", "").encode(), door.page_token.encode()))
            kind, _, given = self.headers.get("Authorization", "").partition(" ")
            try:
                given = b64decode(given, validate=True).decode().partition(":")[2] if kind.lower() == "basic" else ""
            except ValueError:
                given = ""
            return (door.right(given)
                    and bool(self.headers.get("X-OtherPOV")))

        def _handle(self, work: Callable[[str], None], *, token: bool) -> None:
            route = urlsplit(self.path).path
            if password and self.command == "GET" and route.startswith("/ui/"):
                pass                    # the look of the login page, and code anyone can read
            elif password and self.command == "GET" and route == "/" and not self._known():
                self._send(200, (UI / "login.html").read_bytes(), "text/html; charset=utf-8")
                return
            elif password and not (route == "/login" and self.command == "POST") and not self._known():
                self.close_connection = True
                if int(self.headers.get("Content-Length") or 0) <= MAX_BODY:
                    self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self._json({"error": "Wrong password."}, 401)
                return
            if not self._allowed(token=token):
                self.close_connection = True
                # Read what was sent first, or the refusal is lost with it.
                self.rfile.read(min(int(self.headers.get("Content-Length") or 0), MAX_BODY))
                self._json({"error": "not allowed"}, 403)
                return
            try:
                work(route)
            except Problem as exc:
                self._json({"error": str(exc), "kind": exc.kind}, exc.code)
            except Gone as exc:
                self._json({"error": str(exc)}, 410)
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True
            except Exception:
                log.exception("%s %s failed", self.command, route)
                self._json({"error": "Something went wrong inside OtherPOV."}, 500)

        def do_GET(self) -> None:  # noqa: N802
            route = urlsplit(self.path).path
            open_route = route == "/" or route.startswith("/ui/") or _picture(route)
            self._handle(self._get, token=not open_route)

        def _get(self, route: str) -> None:
            if route == "/":
                page = (UI / "index.html").read_text(encoding="utf-8").replace("{{web}}", "1" if password else "")
                self._send(200, page.replace("{{token}}", door.page_token if door else app.token).encode(),
                           "text/html; charset=utf-8")
            elif route.startswith("/ui/"):
                name = route[4:]
                if name not in {p.name for p in UI.iterdir()} or name.endswith(".html"):
                    raise Problem("no such file", 404)
                kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
                kind = {"js": "text/javascript", "css": "text/css", "woff2": "font/woff2"}.get(
                    name.rpartition(".")[2], kind)
                self._send(200, (UI / name).read_bytes(), kind)
            elif ICON.match(route):
                code, body = app.relay("GET", route)
                if code != 200 or not body.startswith(b"\x89PNG"):
                    raise Problem("no artwork", 404)
                self._send(200, body, "image/png", "private, max-age=604800")
            elif m := RANK_ICON.match(route):
                self._send(200, app.rank_icon(int(m[1])), "image/png", "private, max-age=604800")
            elif m := CLIP_FILE.match(route):
                found = app.clips.file(m[1])
                if found is None:
                    raise Problem("That clip has been cleared away. Make it again.", 410)
                self._file(*found)
            elif m := SAVED_FILE.match(route):
                if app.remote:
                    self._pass_on(route)
                else:
                    self._file(app.library.path(m[1], m[2]), app.library.get(m[1])["name"],
                               kind="video/mp4" if m[2] == "mp4" else "image/jpeg", attach=self.path.endswith("?download=1"))
            elif (m := LOCAL_FILE.match(route)) and not password:
                path = app._local_files().get(m[1])
                if path is None or m[2] != "mp4":
                    raise Problem("That clip has been deleted.", 410)
                self._file(path, path.name, attach=False)
            elif route == "/app/saved":
                self._json(app.saved())
            elif route == "/app/saved/chat":
                self._json(app.saved_chat((parse_qs(urlsplit(self.path).query).get("id") or [""])[0]))
            elif route == "/app/local" and not password:
                self._json(app.local())
            elif route == "/app/chat":
                asked = parse_qs(urlsplit(self.path).query)
                self._json(app.old_chat(*((asked.get(k) or [""])[0] for k in ("vod", "from", "to"))))
            elif route == "/app/clip":
                self._json(app.clip_state((parse_qs(urlsplit(self.path).query).get("id") or [""])[0]))
            elif route in READS:
                asked = parse_qs(urlsplit(self.path).query)
                query = {k: asked[k][0] for k in READS[route] if k in asked}
                path = route + (f"?{urlencode(query)}" if query else "")
                code, body = app.job(path, query.get("ticket", "")) if route == "/api/job" else app.relay("GET", path)
                self._json(body, code)
            elif route == "/app/status":
                self._json(app.status())
            elif route == "/app/log":
                self._json({"text": app.log()})
            elif route == "/app/licences":
                folder = ROOT / "licenses"
                self._json([{"name": p.stem, "text": p.read_text(encoding="utf-8", errors="replace")}
                            for p in sorted(folder.glob("*.txt"))])
            else:
                raise Problem("no such page", 404)

        def do_PUT(self) -> None:  # noqa: N802
            self._handle(self._put, token=True)

        def _put(self, route: str) -> None:
            self.close_connection = True
            if not password or not (m := IMPORT.match(route)):
                raise Problem("no such page", 404)
            app.receive(m[1], int(self.headers.get("Content-Length") or 0), self.rfile.read)
            self._json({"ok": True})

        def do_POST(self) -> None:  # noqa: N802
            self._handle(self._post, token=True)

        def _post(self, route: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self.close_connection = True
                raise Problem("too large", 413)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise Problem("expected an object")
            if password:
                if route == "/login":
                    if not self.headers.get("X-OtherPOV"):
                        raise Problem("not allowed", 403)
                    # Behind a relay, the last address is the one the relay saw.
                    who = self.headers.get("X-Forwarded-For", "").rpartition(",")[2].strip() or self.client_address[0]
                    self._cookie = door.open(str(body.get("password") or ""), who[:64],
                                             https=self.headers.get("X-Forwarded-Proto") == "https")
                    self._json({"ok": True})
                    return
                if route not in WEB_POSTS:
                    raise Problem("no such page", 404)
                for key in (*LOCAL, "server_password", "autostart"):
                    body.pop(key, None)
            if route == "/app/settings":
                self._json(app.save(body))
            elif route == "/app/test/pc":
                self._json(app.test_pc(body))
            elif route == "/app/test/server":
                self._json(app.test_server(body))
            elif route == "/app/mine":
                self._json(app.say_so(body))
            elif route == "/app/clip":
                self._json(app.clip(body))
            elif route == "/app/clip/save":
                self._json(app.save_clip(str(body.get("id") or ""), body.get("saved") is True))
            elif route.startswith("/app/saved/") and route in WEB_POSTS:
                self._json(app.saved_change(route.rpartition("/")[2], body))
            elif route == "/app/clip/show":
                app.show_clip(str(body.get("id") or ""))
                self._json({"ok": True})
            elif route == "/app/move":
                self._json(app.move())
            elif route == "/app/ask" and app.remote:
                app._remote_json("POST", route, {"login": str(body.get("login") or "")})
                self._json(app.status())
            elif route == "/app/ask":
                engine = app.engine
                if engine is None:
                    raise Problem("Finish setting up first.", 409, "setup")
                try:
                    engine.ask(str(body.get("login") or ""))
                except RuntimeError as exc:
                    raise Problem(str(exc)) from None
                self._json(app.status())
            elif route == "/app/update/check":
                if not app.updater.check():
                    raise Problem("Couldn't reach GitHub. Try again in a moment.", 502)
                self._json(app.status())
            elif route == "/app/update/install":
                if not app.updater.install():
                    raise Problem("There's nothing to install from here.", 409)
                self._json(app.status())
            elif route == "/app/show":
                app.on_show()
                self._json({"ok": True})
            elif route == "/api/search":
                code, reply = app.search(body)
                self._json(reply, code)
            elif route == "/api/cancel":
                if app.engine is not None:
                    app.engine.put_off.pop(str(body.get("ticket") or ""), None)
                code, reply = app.relay("POST", route, {"ticket": str(body.get("ticket") or "")})
                self._json(reply, code)
            else:
                raise Problem("no such page", 404)

    return Handler


def serve(app: App, port: int = PORT) -> tuple[ThreadingHTTPServer, str]:
    with socket.socket() as probe:
        probe.settimeout(0.3)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            port = 0  # something else has it; any free one will do
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", port), make_handler(app, lambda: httpd.server_address[1]))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="app").start()
    # The name and not the number: Twitch's player accepts "localhost" as a
    # parent and refuses an address.
    return httpd, f"http://localhost:{httpd.server_address[1]}/"
