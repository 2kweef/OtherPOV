"""The scanner, run inside the app, and the timer that sets it going.

The scanner is clipsvalorant's own server, unchanged, on a private loopback
port with a password made up at start. The app talks to it exactly as it would
talk to one on another machine, so there is one way of reaching a scanner and
not two.
"""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from clipsvalorant import web
from clipsvalorant.config import Config

from .settings import Settings

log = logging.getLogger(__name__)

GAME = "VALORANT-Win64-Shipping.exe"
RETRY_S = 30 * 60
FIRST_LOOK_S = 60


def config_from(settings: Settings) -> Config:
    first = settings["accounts"][0]
    name, _, tag = first["riot_id"].partition("#")
    data = settings.folder / "data"
    data.mkdir(parents=True, exist_ok=True)
    return Config(
        henrik_api_key=settings.secrets.get("henrik_key"),
        riot_name=name, riot_tag=tag, region=first["region"],
        # The same name the scanner gives every other account, so reordering
        # the list can never point one account at another's file.
        db_path=data / f"ui-{web.slug(f'{name}-{tag}')}.db",
        twitch_client_id=settings["twitch_id"],
        twitch_client_secret=settings.secrets.get("twitch_secret"),
    )


def game_running() -> bool:
    """Is Valorant open? Asks Windows for the process list and nothing else."""
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {GAME}", "/NH"],
            capture_output=True, text=True, timeout=15, creationflags=0x08000000,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return GAME[:20].lower() in out.lower()


def streams_found(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            return int(conn.execute(
                "SELECT COUNT(*) FROM encounter WHERE verdict IN ('confirmed','likely')"
                " AND vod_id IS NOT NULL"
            ).fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


class Engine:
    def __init__(
        self, settings: Settings, notify: Callable[[str, str], None] = lambda *_: None,
        runner: Callable[..., None] | None = None,
    ) -> None:
        self.settings = settings
        self.notify = notify
        self.password = secrets.token_urlsafe(24)
        os.environ[web.PASSWORD_ENV] = self.password
        if settings["light_cpu"]:
            os.environ["CLIPS_CPU"] = str(max(1, min(2, os.cpu_count() or 1)))
        else:
            os.environ.pop("CLIPS_CPU", None)
        self.cfg = config_from(settings)
        self.state = web.State(cfg=self.cfg, **({"runner": runner} if runner else {}))
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(self.state))
        self._httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._stop = threading.Event()
        self._retry: dict[str, float] = {}
        self._started = time.time()
        self.waiting_for_game = False
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="engine").start()
        threading.Thread(target=self._timer, daemon=True, name="timer").start()

    def stop(self) -> None:
        self._stop.set()
        queue = self.state._queue
        if queue is not None:
            with queue._cv:
                jobs = [*queue._waiting, *queue._running.values()]
            for job in jobs:
                try:
                    queue.cancel(job.id)
                except KeyError:
                    pass
        self.state.close()
        self._httpd.shutdown()
        self._httpd.server_close()

    def options(self, acct: dict[str, str]) -> dict[str, Any]:
        queue = self.settings["queue"]
        return {
            "days": self.settings["days"], "fetch": web.MAX_FETCH, "watch": True,
            "mode": None if queue == "any" else queue, "region": acct["region"],
        }

    # -- timed scans

    def next_due(self, acct: dict[str, str]) -> float | None:
        hours = self.settings["every_hours"]
        if not hours:
            return None
        key = acct["riot_id"].lower()
        due = self.settings["last_scan"].get(key, 0) + hours * 3600
        return max(due, self._started + FIRST_LOOK_S, self._retry.get(key, 0))

    def upcoming(self) -> float | None:
        times = [t for a in self.settings["accounts"] if (t := self.next_due(a)) is not None]
        return min(times) if times else None

    def _timer(self) -> None:
        while not self._stop.wait(20):
            try:
                self.tick()
            except Exception:  # a timer that dies says nothing, forever
                log.exception("timed scan failed")

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        due = [a for a in self.settings["accounts"]
               if (t := self.next_due(a)) is not None and t <= now]
        if not due:
            self.waiting_for_game = False
            return
        if self.settings["pause_in_game"] and game_running():
            self.waiting_for_game = True
            return
        self.waiting_for_game = False
        self.scan(due[0])

    def scan(self, acct: dict[str, str]) -> None:
        """One account, start to finish, on whichever thread asked."""
        riot_id, key = acct["riot_id"], acct["riot_id"].lower()
        path = web.config_for(self.cfg, riot_id).db_path
        before = streams_found(path)
        try:
            job = self.state.queue.submit(
                riot_id, client=f"timer:{key}", **self.options(acct))
        except RuntimeError:
            self._retry[key] = time.time() + RETRY_S
            return
        while job.state in ("queued", "running"):
            if self._stop.wait(1):
                return
        if job.state != "done":
            self._retry[key] = time.time() + RETRY_S
            return
        self.settings.mark_scanned(riot_id, time.time())
        fresh = streams_found(path) - before
        if fresh > 0 and self.settings["notify"]:
            what = "1 new stream" if fresh == 1 else f"{fresh} new streams"
            self.notify("New clips found", f"{what} from {riot_id}'s matches")
