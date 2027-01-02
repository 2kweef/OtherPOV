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
import threading
import time
from collections.abc import Callable
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from clipsvalorant import db, web
from clipsvalorant.cancel import Cancelled
from clipsvalorant.config import Config
from clipsvalorant.henrik import HenrikClient
from clipsvalorant.twitch import TwitchClient
from clipsvalorant.vod import FrameReader, missing_tools

from . import lookback, povs
from .settings import Settings

log = logging.getLogger(__name__)

RETRY_S = 30 * 60
FIRST_LOOK_S = 60
PAUSED = "Searching saved streams waits for this scan"
LOOK_AGAIN_S = 5 * 60
PEEK_S = 5 * 60                 # how often to ask whether there's a new finished match
LET_IT_SAVE_S = 5 * 60          # and how long Twitch gets to catch up before looking for it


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


class _Held:
    """A scan whose "finished" is kept back until the second half is done too.

    And which, when the app wants to restart, stops as one match ends.
    """

    def __init__(self, job: Any, resting: Callable[[], bool] = lambda: False) -> None:
        self.__dict__.update(_job=job, ended="", _resting=resting)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._job, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "state":
            self.__dict__["ended"] = value
        elif name != "finished":
            setattr(self._job, name, value)

    def step(self, phase: str, **where: Any) -> None:
        self._job.step(phase, **where)
        if phase != "done" and self._resting():
            self._job.token.cancel()


def scan_then_compare(store: povs.Store, tools: Callable[[Config], povs.Tools | None], *,
                      sift: Callable[..., None] | None = None, resting: Callable[[], bool] = lambda: False) -> Callable[..., None]:
    """The scanner's own search by name, then ours by scoreboard.

    `sift` is told, for each account and match, which live streams are left.
    """

    def run(cfg: Config, job: Any, **options: Any) -> None:
        held = _Held(job, resting)
        web.run_search(cfg, held, **options)
        if held.ended == "done" and cfg.has_twitch and store.count():
            acct = web.config_for(cfg, job.riot_id)
            kit = None
            try:
                kit = tools(acct)
                if kit is not None:
                    povs.find(
                        acct.db_path, store, kit, since=int(time.time() - povs.KEEP_S),
                        say=job.say, step=lambda n, of: held.step("scores", done=n, total=of),
                        cancel=job.token, sifted=partial(sift, acct.db_path.stem) if sift else None)
            except Cancelled:
                held.ended = "cancelled"
                job.say("Stopped. Anything already found has been kept.")
            except Exception as exc:
                # What the first half found still stands, so say so and end well.
                log.exception("comparing scoreboards failed")
                job.say(f"! Couldn't compare scoreboards: {type(exc).__name__}: {exc}")
            finally:
                if kit is not None:
                    kit.twitch.__exit__(None, None, None)
            job.step("done")
        job.finished = time.time()
        job.state = held.ended or "done"

    return run


def real_tools(cfg: Config) -> povs.Tools | None:
    from .scoreboard import ScoreReader

    if missing_tools():
        log.warning("not comparing scoreboards: missing %s", ", ".join(missing_tools()))
        return None
    light = os.environ.get("CLIPS_CPU", "").isdigit()
    workers = 2 if light else max(2, min(4, (os.cpu_count() or 2) // 2))
    return povs.Tools(
        twitch=TwitchClient(cfg.twitch_client_id, cfg.twitch_client_secret),
        frame=FrameReader(cfg.db_path.parent / "scoreframes").frame,
        readers=[ScoreReader() for _ in range(min(workers, os.cpu_count() or 1))])


class _Patience:
    """Waits while a scan runs, and stops when the app is about to restart."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def check(self) -> None:
        self.engine._go(False)
        if self.engine.resting:
            raise lookback.Stopped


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
        self.strips = povs.Store(self.cfg.db_path.parent / "scoreboards" / "strips.sqlite")
        self.recorder = povs.Recorder(
            self.strips, self.cfg.twitch_client_id, self.cfg.twitch_client_secret, self.cfg.region,
            seen=lambda rows: self.index.add_channels(rows, live=True))
        self.index = lookback.Index(self.cfg.db_path.parent / "scoreboards" / "lookback.sqlite")
        self.looking = ""               # what it's doing now, for the page
        self.looking_for = ""           # and for which account
        self.looked: dict[str, dict[str, Any]] = {}     # how each account's last search ended
        self._plan: list[str] = []
        self.asked: dict[str, Any] = {}     # the last streamer somebody asked about
        self._ask = threading.Event()
        self._eyes: lookback.Lookback | None = None
        # Getting ready to restart: nothing new is begun, and what's going on
        # stops at the next place where stopping loses nothing.
        self.resting = False
        self.put_off: dict[str, dict[str, Any]] = {}    # scans that will carry on afterwards, by ticket
        self._looking_now = False
        self.state = web.State(cfg=self.cfg, runner=runner or scan_then_compare(
            self.strips, real_tools, sift=self._sifted, resting=lambda: self.resting))
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(self.state))
        self._httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._stop = threading.Event()
        self._retry: dict[str, float] = {}
        self._peeked: dict[str, float] = {}
        self._new: dict[str, float] = {}        # accounts with a finished match to look for, and since when
        self._seen: set[str] = set()
        self._started = time.time()
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="engine").start()
        threading.Thread(target=self._timer, daemon=True, name="timer").start()
        threading.Thread(target=self._record, daemon=True, name="recorder").start()
        threading.Thread(target=self._look_back, daemon=True, name="lookback").start()

    def stop(self) -> None:
        self._stop.set()
        self._ask.set()
        self._stop_scans()
        self.state.close()
        self._httpd.shutdown()
        self._httpd.server_close()

    # -- restarting without losing anything

    def rest(self) -> None:
        """Bring everything to a stop, each thing at its own convenient place."""
        self.resting = True
        queue = self.state._queue
        if queue is None:
            return
        with queue._cv:
            waiting, running = list(queue._waiting), list(queue._running.values())
        for job in [*waiting, *running]:
            self.put_off[job.id] = {"ticket": job.id, "riot_id": job.riot_id, "client": job.client, "options": job.options}
        for job in waiting:
            queue.cancel(job.id)
        for job in running:
            # Checking a match is seen through. Anything else is kept as it goes.
            if job.phase not in ("resolve", "done"):
                job.token.cancel()

    def idle(self) -> bool:
        return not (self.recorder.busy or self.scanning() or self._looking_now or self.asked.get("state") == "running")

    def paused(self, ticket: str) -> dict[str, Any] | None:
        """A scan put off until after the restart, as the page would see it."""
        queue = self.state._queue
        if ticket not in self.put_off or queue is None:
            return None
        try:
            job = queue.snapshot(ticket)
        except KeyError:
            return None
        return {**job, "state": "running", "phase": "paused"} if job.get("state") == "cancelled" else None

    def remember(self) -> dict[str, Any]:
        """What was under way, for the next run to carry on with."""
        queue, scans = self.state._queue, dict(self.put_off)
        if queue is not None:
            with queue._cv:
                left = [*queue._running.values(), *queue._waiting]
            scans.update((j.id, {"ticket": j.id, "riot_id": j.riot_id, "client": j.client, "options": j.options}) for j in left)
            live = {j.id for j in left}
            scans = {t: s for t, s in scans.items() if t in live or queue.snapshot(t).get("state") == "cancelled"}
        return {"scans": list(scans.values()), "looked": self.looked,
                "ask": self.asked["login"] if self.asked.get("state") == "running" else ""}

    def resume(self, left: dict[str, Any]) -> None:
        self.looked.update(left.get("looked") or {})
        for scan in reversed(left.get("scans") or []):      # each goes to the front
            log.info("carrying on with the scan from before the restart")
            job = self.state.queue.restore({**scan, "resumes": 0})
            job.notes.clear()                               # its words are about somebody else's host
            job.lines[:] = ["Carrying on from before the update. Matches already checked are skipped."]
            if str(scan["client"]).startswith("timer:"):
                path = web.config_for(self.cfg, job.riot_id).db_path
                threading.Thread(target=self._see_out, args=(job, job.riot_id, streams_found(path)), daemon=True, name="resumed").start()
        if left.get("ask"):
            try:
                self.ask(str(left["ask"]))
            except RuntimeError:
                pass

    def _sifted(self, account: str, line: povs.Timeline, live: int, left: dict[str, int]) -> None:
        self.index.sift(account, line.match_id, live, left)

    def _stop_scans(self) -> bool:
        queue = self.state._queue
        if queue is None:
            return False
        with queue._cv:
            jobs = [*queue._waiting, *queue._running.values()]
        for job in jobs:
            try:
                queue.cancel(job.id)
            except KeyError:
                pass
        return bool(jobs)

    # -- keeping scoreboards. Nothing here knows or asks whether Valorant is open.

    def recording(self) -> bool:
        return not self._stop.is_set() and self.cfg.has_twitch and self.settings["record"] != "off"

    def _record(self) -> None:
        while not self._stop.wait(5):
            try:
                self.recorder.run(self.recording, self._stop.wait,
                                  lambda: povs.SWEEP_S if self.settings["record"] == "often" else povs.SLOW_SWEEP_S,
                                  more=lambda: not self.resting)
            except Exception:
                log.exception("recording scoreboards failed")

    # -- saved streams, behind everything else

    def scanning(self) -> bool:
        queue = self.state._queue
        if queue is None:
            return False
        with queue._cv:
            return bool(queue._waiting or queue._running)

    def ask(self, login: str) -> None:
        """Check one streamer next, ahead of everything else."""
        if self.resting:
            raise RuntimeError("OtherPOV is about to update. Try again in a few minutes.")
        if not self.cfg.has_twitch or missing_tools():
            raise RuntimeError("Checking a streamer needs your Twitch keys. Add them in Settings.")
        if self.asked.get("state") == "running":
            raise RuntimeError("Still checking the last one. Try again in a moment.")
        self.asked = {"state": "running", "login": login[:80], "text": "Starting"}
        self._ask.set()

    def plan(self) -> list[str]:
        """Accounts to search saved streams for, the one being looked at first."""
        first, off = self.settings["search_first"], self.settings["not_searched"]
        wanted = [a["riot_id"] for a in self.settings["accounts"] if a["riot_id"].lower() not in off]
        return sorted(wanted, key=lambda x: x.lower() != first)

    def _go(self, asked: bool) -> None:
        """Called between one frame and the next: carry on, wait, or stop."""
        doing = "Searching saved streams"
        while not self._stop.is_set():
            if not asked and (self._ask.is_set() or not self.settings["older"] or self.plan() != self._plan):
                raise lookback.Stopped
            if not self.scanning():
                if self.looking == PAUSED:
                    self.looking = doing
                return
            if not asked and self.looking != PAUSED:
                doing, self.looking = self.looking, PAUSED
            self._stop.wait(1)
        raise lookback.Stopped

    def _looker(self) -> lookback.Lookback:
        if self._eyes is None:
            from .scoreboard import ScoreReader

            self._eyes = lookback.Lookback(
                self.index, lambda: TwitchClient(self.cfg.twitch_client_id, self.cfg.twitch_client_secret),
                lookback.Eyes(self.cfg.db_path.parent / "lookframes"),
                [ScoreReader() for _ in range(2)], self.cfg.region, nap=self._stop.wait,
                workers=lambda: 1 if self.settings["one_at_a_time"] else 4)
            self._eyes.enough = lambda: self.resting
        return self._eyes

    def _look_back(self) -> None:
        wait = 90.0
        while not self._stop.is_set():
            until, plan = time.time() + wait, self.plan()
            # Somebody asking for an account again shouldn't wait out the nap.
            while time.time() < until and not self._ask.wait(1):
                if self.looked and len(self.plan()) > len(plan):
                    break
            if self._stop.is_set():
                return
            asked = self._ask.is_set()
            if self.resting and not asked:
                wait = 1
                continue
            self._looking_now = True
            self._ask.clear()
            try:
                wait = self.look_back(asked)
            except Exception:
                log.exception("looking back failed")
                if not asked and self.looking_for:
                    self._ended("Something went wrong searching saved streams", bad=True)
                if asked:
                    self.asked = {"state": "failed", "text": "Something went wrong. Try again."}
                wait = LOOK_AGAIN_S
            finally:
                self._looking_now = False
            self.looking = self.looking_for = ""

    def _checked(self, more: int = 0) -> int:
        """Streams looked at for this account since the app opened."""
        return self.looked.get(self.looking_for.lower(), {}).get("checked", 0) + more

    def _ended(self, text: str, *, bad: bool = False) -> None:
        self.looked[self.looking_for.lower()] = {"text": text, "bad": bad, "when": int(time.time()),
                       "checked": self._checked(), "again": int(time.time() + LOOK_AGAIN_S) if bad else 0}

    def look_back(self, asked: bool) -> float:
        """One pass. Returns how long to leave it before the next."""
        paths = [web.config_for(self.cfg, a["riot_id"]).db_path for a in self.settings["accounts"]]
        since = time.time() - self.settings["days"] * 86400
        if asked:
            def say(text: str) -> None:
                self.asked = {**self.asked, "text": text}
            try:
                text = self._looker().channel(self.asked["login"], paths, since, lambda: self._go(True), say)
                self.asked = {"state": "done", "text": text}
            except lookback.Stopped:
                pass
            except (ValueError, lookback.Unavailable, lookback.TwitchError) as exc:
                self.asked = {"state": "failed", "text": str(exc) if isinstance(exc, ValueError) else "Twitch didn't answer. Try again in a few minutes."}
            return 5
        if not self.settings["older"] or not self.cfg.has_twitch or missing_tools():
            return 60

        def note(text: str) -> None:
            self.looking = text

        self._plan = self.plan()
        for riot_id in self._plan:
            self.looking_for, path = riot_id, web.config_for(self.cfg, riot_id).db_path
            before = streams_found(path)
            try:
                self._go(False)
                look = self._looker()
                self._compare(path, look)
                look.run([path], since, lambda: self._go(False), note)
                checked = self._checked(look.checked)
                self._ended(f"Searched {look.matches} match{'' if look.matches == 1 else 'es'}, {checked:,} streams checked")
                self.looked[riot_id.lower()]["checked"] = checked
            except lookback.Stopped:
                return 2
            except (lookback.Unavailable, lookback.TwitchError) as exc:
                log.warning("looking back stopped: %s", exc)
                self._ended(f"Searching saved streams stopped: {str(exc)[:120]}", bad=True)
                return LOOK_AGAIN_S
            finally:
                fresh = streams_found(path) - before
                if fresh > 0 and self.settings["notify"]:
                    self.notify("New clips found", f"{fresh} more stream{'' if fresh == 1 else 's'} in {riot_id}'s matches")
        return LOOK_AGAIN_S

    def _compare(self, path: Path, look: lookback.Lookback) -> None:
        """Go through the live pictures of any match a scan hasn't yet."""
        since = int(time.time() - povs.KEEP_S)
        if not path.exists() or not self.strips.count():
            return
        with db.session(path) as conn:
            if not povs.waiting_for(conn, path.stem, self.strips, since):
                return
        frames = FrameReader(self.cfg.db_path.parent / "liveframes")
        self.looking = "Going through the live pictures of your last match"
        povs.find(path, self.strips, povs.Tools(look.twitch, frames.frame, look.readers), since=since,
                  say=lambda text: log.info("%s", text), step=lambda *_: None, cancel=_Patience(self),
                  sifted=partial(self._sifted, path.stem))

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

    def peek(self, acct: dict[str, str], now: float) -> bool:
        """Has this account finished a match since the last scan? One request, to HenrikDev.

        Nothing is asked of the game: HenrikDev lists a match once it's over.
        Each one starts a scan once, whatever comes of it.
        """
        key = acct["riot_id"].lower()
        if now - self._peeked.get(key, 0) >= PEEK_S:
            self._peeked[key] = now
            try:
                newest = self._newest(acct)
            except Exception as exc:        # busy, or down: there's always the next time
                log.info("couldn't look for a new match: %s", type(exc).__name__)
                return False
            if newest and newest not in self._seen and not self._have(acct, newest):
                self._seen.add(newest)
                self._new[key] = now
        if key in self._new and now - self._new[key] >= LET_IT_SAVE_S and not self.scanning():
            del self._new[key]
            log.info("a match has finished, so scanning")
            return True
        return False

    def _newest(self, acct: dict[str, str]) -> str:
        name, _, tag = acct["riot_id"].rpartition("#")
        with HenrikClient(self.cfg.henrik_api_key) as client:
            got = client.recent_matches(name, tag, acct["region"], mode=self.options(acct)["mode"], size=1)
        return got[0].id if got else ""

    def _have(self, acct: dict[str, str], match_id: str) -> bool:
        path = web.config_for(self.cfg, acct["riot_id"]).db_path
        if not path.exists():
            return True         # never scanned, which the timer sees to
        with db.session(path) as conn:
            return conn.execute("SELECT 1 FROM match WHERE id = ?", (match_id,)).fetchone() is not None

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        if self.resting:
            return
        if self.settings["every_hours"]:
            for acct in self.settings["accounts"]:
                if self.peek(acct, now):
                    self.scan(acct)
                    return
        due = [a for a in self.settings["accounts"]
               if (t := self.next_due(a)) is not None and t <= now]
        if due:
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
        self._see_out(job, riot_id, before)

    def _see_out(self, job: Any, riot_id: str, before: int) -> None:
        """Wait for a scan nobody is watching, and say what it found."""
        key, path = riot_id.lower(), web.config_for(self.cfg, riot_id).db_path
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
