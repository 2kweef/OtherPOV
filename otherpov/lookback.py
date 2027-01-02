"""Finding streamers in matches played before anything was being watched.

`povs` needs previews saved while a match was on. For older matches there are
none, but the broadcasts themselves are usually still up. So this works from
the other end: collect the channels that stream Valorant, ask each what it
has saved, and for every broadcast that was running during a match look at the
score in one frame. Nearly all of them are showing some other score and are
done with. The few that aren't go through the same proof as everything else:
the score and the round clock agreeing in at least four rounds.

It is slow, so it runs behind everything else, newest match first, and writes
down each broadcast it has looked at so stopping loses nothing.

Most of that is for matches from before the app was running. For one played
while it was, `povs` has already gone through pictures of every live stream,
and only the handful those couldn't settle are opened here.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx

from clipsvalorant import calibrate, db, vod as vods
from clipsvalorant.twitch import TwitchError, Vod, parse_duration, to_epoch

from . import povs
from .povs import EAST, SKIP, Fit, Reading, Timeline
from .scoreboard import Hud, strip

log = logging.getLogger(__name__)

LANGUAGES = ("en", "fr", "de", "es", "it", "pt", "pl", "tr", "ru", "uk", "ar", "nl", "cs", "sk", "hu",
             "ro", "bg", "el", "fi", "sv", "da", "no", "other", *sorted(EAST))
LISTS = [(p, s) for p in ("day", "week", "month") for s in ("views", "trending", "time")]
ROSTER_EVERY_S = 24 * 3600
LIST_EVERY_S = 6 * 3600
KEEP_DAYS = 60
SETTLE_S = 2 * 3600                 # a match this recent is left to the previews
OVERLAP = 0.6                       # how much of a match a broadcast must hold
PROBES = (0.6, 0.35, 0.8)           # where in a match to look first
BATCH = 16                          # broadcasts opened by one yt-dlp
RETRY_BATCH = 4                     # and by the next, for any it was too slow for
OPENERS = 4                         # and how many of those run at once, ahead of the looking
PER_REQUEST_S = 0.12                # leaves a third of Twitch's quota for scans
NAMED_SETTLE_S = 15 * 60
QUIET_S = 14 * 86400                # a channel not seen for this long
QUIET_EVERY_S = 7 * 86400           # is only asked what it has saved this often
NAMED_AGAIN_S = 3 * 3600            # a stream can take a while to be saved
LOGIN = re.compile(r"^[a-z0-9_]{2,25}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS channel (
    id TEXT PRIMARY KEY, login TEXT NOT NULL, name TEXT NOT NULL, listed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS vod (
    id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, title TEXT NOT NULL,
    created INTEGER NOT NULL, length INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS vod_created ON vod (created);
CREATE TABLE IF NOT EXISTS looked (
    account TEXT NOT NULL, match_id TEXT NOT NULL, vod_id TEXT NOT NULL, PRIMARY KEY (account, match_id, vod_id)
);
CREATE TABLE IF NOT EXISTS sifted (
    account TEXT NOT NULL, match_id TEXT NOT NULL, live INTEGER NOT NULL, PRIMARY KEY (account, match_id)
);
CREATE TABLE IF NOT EXISTS undecided (
    account TEXT NOT NULL, match_id TEXT NOT NULL, channel_id TEXT NOT NULL, rank INTEGER NOT NULL,
    PRIMARY KEY (account, match_id, channel_id)
);
CREATE TABLE IF NOT EXISTS met (
    account TEXT NOT NULL, match_id TEXT NOT NULL, channel_id TEXT NOT NULL, PRIMARY KEY (account, match_id, channel_id)
);
CREATE TABLE IF NOT EXISTS note (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""


class Unavailable(RuntimeError):
    """Twitch isn't answering. Nothing was learnt, so nothing is written down."""


class Stopped(Exception):
    pass


UNSEEN = object()           # not looked at, because the app is about to restart


def guesses(player: str) -> set[str]:
    """Twitch names somebody with this Riot name might have."""
    out = set()
    for base in {re.sub(r"[^a-z0-9_]", "", player.lower()), re.sub(r"[^a-z0-9]+", "_", player.lower()).strip("_")}:
        if len(base) >= 3:
            out |= {base, *(base + end for end in ("tv", "_tv", "ttv", "_ttv", "live", "_live", "_", "__", "val", "_val", "vlr")),
                    *(start + base for start in ("ttv", "its", "im"))}
    # Twitch refuses a whole request over one name it could never have given
    # out, and none begins with an underscore.
    return {x for x in out if 4 <= len(x) <= 25 and x[0] != "_"}


class Index:
    """Who streams Valorant, and what each of them has saved."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as conn:
            conn.executescript(SCHEMA)
            if "live_at" not in {r[1] for r in conn.execute("PRAGMA table_info(channel)")}:
                with conn:
                    conn.execute("ALTER TABLE channel ADD COLUMN live_at INTEGER NOT NULL DEFAULT 0")

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=20)
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _do(self, sql: str, rows: Iterable[tuple[Any, ...]]) -> None:
        with closing(self._open()) as conn, conn:
            conn.executemany(sql, list(rows))

    def _all(self, sql: str, *args: Any) -> list[tuple[Any, ...]]:
        with closing(self._open()) as conn:
            return conn.execute(sql, args).fetchall()

    def add_channels(self, rows: Iterable[tuple[str, str, str]], *, live: bool = False) -> None:
        rows = list(rows)
        self._do("INSERT INTO channel (id, login, name) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET "
                 "login = excluded.login, name = excluded.name", rows)
        if live:
            now = int(time.time())
            self._do("UPDATE channel SET live_at = ? WHERE id = ?", [(now, r[0]) for r in rows])

    def add_vods(self, found: Iterable[Vod]) -> None:
        self._do("INSERT INTO vod VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET length = excluded.length",
                 ((v.id, v.channel_id, v.title, v.created_epoch, v.duration_s) for v in found if v.created_epoch))

    def mark_listed(self, channel_id: str) -> None:
        self._do("UPDATE channel SET listed = ? WHERE id = ?", [(int(time.time()), channel_id)])

    def unlisted_since(self, when: float) -> list[str]:
        return [r[0] for r in self._all("SELECT id FROM channel WHERE listed < ? ORDER BY listed", int(when))]

    def worth_listing(self, when: float) -> list[str]:
        """The same, without the channels that hardly stream any more. Busiest lately first."""
        now = time.time()
        return [r[0] for r in self._all(
            "SELECT id FROM channel c WHERE listed < ? AND (listed < ? OR live_at > ?"
            " OR EXISTS (SELECT 1 FROM vod v WHERE v.channel_id = c.id AND v.created > ?)) ORDER BY live_at DESC, listed",
            int(when), int(now - QUIET_EVERY_S), int(now - QUIET_S), int(now - QUIET_S))]

    # What the live pictures left to do.

    def sift(self, account: str, match_id: str, live: int, left: dict[str, int]) -> None:
        with closing(self._open()) as conn, conn:
            conn.execute("DELETE FROM undecided WHERE account = ? AND match_id = ?", (account, match_id))
            conn.executemany("INSERT INTO undecided VALUES (?,?,?,?)", [(account, match_id, c, r) for c, r in left.items()])
            conn.execute("INSERT OR REPLACE INTO sifted VALUES (?,?,?)", (account, match_id, live))

    def sifted(self, account: str) -> set[str]:
        return {r[0] for r in self._all("SELECT match_id FROM sifted WHERE account = ?", account)}

    def undecided(self, account: str, match_id: str) -> dict[str, int]:
        return dict(self._all("SELECT channel_id, rank FROM undecided WHERE account = ? AND match_id = ?", account, match_id))

    # Streamers met before, checked against matches with the same players in.

    def met(self, account: str, match_id: str) -> set[str]:
        return {r[0] for r in self._all("SELECT channel_id FROM met WHERE account = ? AND match_id = ?", account, match_id)}

    def mark_met(self, account: str, match_id: str, channels: Iterable[str]) -> None:
        self._do("INSERT OR IGNORE INTO met VALUES (?,?,?)", [(account, match_id, c) for c in channels])

    def channel(self, channel_id: str) -> tuple[str, str]:
        rows = self._all("SELECT login, name FROM channel WHERE id = ?", channel_id)
        return rows[0] if rows else ("", "")

    def like(self, names: list[str]) -> list[tuple[str, str, str]]:
        """Known channels called something like one of these players."""
        return [r for r in self._all("SELECT id, login, name FROM channel")
                if any(povs.alike(n, r[1]) or povs.alike(n, r[2]) for n in names)]

    def channels(self) -> int:
        return self._all("SELECT COUNT(*) FROM channel")[0][0]

    def during(self, line: Timeline, channel: str = "") -> list[Vod]:
        """Broadcasts that hold most of a match."""
        start, end = line.zero, line.zero + line.length
        rows = self._all("SELECT id, channel_id, title, created, length FROM vod WHERE created BETWEEN ? AND ?"
                         + (" AND channel_id = ?" if channel else ""),
                         int(start - 72 * 3600), int(end), *([channel] if channel else []))
        return [_vod(*r) for r in rows if min(end, r[3] + r[4]) - max(start, r[3]) >= OVERLAP * line.length]

    def looked(self, account: str, match_id: str) -> set[str]:
        return {r[0] for r in self._all("SELECT vod_id FROM looked WHERE account = ? AND match_id = ?", account, match_id)}

    def mark_looked(self, account: str, match_id: str, vod_id: str) -> None:
        self._do("INSERT OR IGNORE INTO looked VALUES (?,?,?)", [(account, match_id, vod_id)])

    def note(self, name: str) -> int:
        rows = self._all("SELECT value FROM note WHERE name = ?", name)
        return rows[0][0] if rows else 0

    def set_note(self, name: str, value: float) -> None:
        self._do("INSERT OR REPLACE INTO note VALUES (?,?)", [(name, int(value))])

    def prune(self) -> None:
        self._do("DELETE FROM vod WHERE created < ?", [(int(time.time() - KEEP_DAYS * 86400),)])


def _vod(vod_id: str, channel: str, title: str, created: int, length: int) -> Vod:
    return Vod(id=vod_id, channel_id=channel, stream_id=None, title=title,
               created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created)), created_epoch=created,
               duration_s=length, url=f"https://www.twitch.tv/videos/{vod_id}")


class Eyes(vods.FrameReader):
    """Single frames from many broadcasts, as cheaply as they can be had."""

    def __init__(self, cache: Path) -> None:
        super().__init__(cache)
        self._opened = time.time()

    def fresh(self) -> None:
        """Forget old addresses. Called between matches, never during one."""
        if time.time() - self._opened > 4 * 3600:       # the addresses run out
            self._playlists.clear()
            self._indexes.clear()
            self._opened = time.time()

    def prepare(self, wanted: list[str]) -> set[str]:
        """Find where several broadcasts are kept, with one yt-dlp between them.

        Returns the ones Twitch was too slow to answer for, to try another day.
        """
        wanted = [v for v in wanted if v not in self._playlists]
        got: dict[str, str] = {}
        left, slow = wanted, False
        # One that hangs holds up the rest, so what is left goes again in
        # smaller groups, over IPv4 in case it's a half-working IPv6.
        for size, extra in ((len(wanted), []), (RETRY_BATCH, ["--force-ipv4"])):
            late: list[str] = []
            for i in range(0, len(left), size or 1):
                part = left[i:i + size]
                urls, finished = self._ask(part, extra)
                got.update(urls)
                if not finished:
                    slow = True
                    late += [v for v in part if v not in urls]
                    if extra and not urls:          # it isn't getting better
                        late += left[i + size:]
                        break
            left = late
            if not left:
                break
            log.info("Twitch was slow to open %d of %d broadcast(s)", len(left), len(wanted))
        # Some are always gone or for subscribers only. All of a full batch
        # failing is Twitch or the connection, and says nothing about them.
        if wanted and not got and (len(left) == len(wanted) or len(wanted) >= 6):
            raise Unavailable("Twitch took too long to answer" if slow else "Twitch wouldn't open any broadcasts")
        for v in wanted:
            if v not in left:
                self._playlists[v] = got.get(v)
        return set(left)

    @staticmethod
    def _ask(wanted: list[str], extra: list[str]) -> tuple[dict[str, str], bool]:
        """Addresses by broadcast, and whether yt-dlp got through them all."""
        try:
            out = subprocess.run(
                ["yt-dlp", "--ignore-errors", "--no-warnings", "--simulate", "--socket-timeout", "15", *extra,
                 "-f", "wv*[height>=400]/bv*", "--print", "%(id)s\t%(url)s",
                 *(f"https://www.twitch.tv/videos/{v}" for v in wanted)],
                capture_output=True, text=True, timeout=60 + 10 * len(wanted), creationflags=vods._QUIET).stdout
            finished = True
        except subprocess.TimeoutExpired as exc:        # keep what it had managed
            out, finished = exc.stdout or "", False
            if isinstance(out, bytes):
                out = out.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unavailable(f"couldn't start yt-dlp: {type(exc).__name__}") from exc
        got = {}
        for row in out.splitlines(keepends=True):
            vod_id, _, url = row.partition("\t")
            if url.startswith("http") and url.endswith("\n"):       # not one cut off half way
                got[vod_id.strip().lstrip("v")] = url.strip()
        return got, finished

    def glance(self, vod_id: str, at: float) -> tuple[float, Path | None]:
        """The start of the piece holding `at`, and when that is.

        Reading from the start of a piece means only its first moments are
        downloaded and one picture decoded, not ten seconds of video.
        """
        index = self.index(vod_id)
        hit = index.covering(at) if index else None
        if hit is None:
            return at, None
        i, _ = hit
        dest = self.cache_dir / f"{vod_id}_{i}_{threading.get_ident()}.png"
        spec = dest.with_suffix(".m3u8")
        try:
            spec.write_text(vods.one_segment_playlist(index, i), encoding="utf-8")
            return index.starts[i], self._run_ffmpeg(
                [*vods.LOCAL_HLS_ARGS, "-probesize", "150000", "-analyzeduration", "0", "-i", str(spec)], dest)
        except OSError:
            return index.starts[i], None
        finally:
            try:
                spec.unlink(missing_ok=True)
            except OSError:
                pass


class Lookback:
    def __init__(self, index: Index, twitch: Callable[[], Any], eyes: Any, readers: list[Any], region: str,
                 *, nap: Callable[[float], Any] = time.sleep, workers: Callable[[], int] = lambda: 4) -> None:
        self.index, self.eyes, self.readers, self.region = index, eyes, readers, region
        self._make, self._client, self._nap, self._workers = twitch, None, nap, workers
        self._places: dict[str, tuple[float, float]] = {}
        # Turns true when the app wants to restart. Broadcasts already being
        # looked at are finished, and no more are begun.
        self.enough: Callable[[], bool] = lambda: False
        self.matches = self.checked = self.failed = 0      # in this run, to report

    def _patiently(self, ask: Callable[[], Any]) -> Any:
        """Ask Twitch, allowing for the connection dropping now and then."""
        for wait in (2, 8, 20, None):
            try:
                return ask()
            except httpx.HTTPError as exc:
                if wait is None:
                    raise Unavailable(f"the connection to Twitch keeps failing ({type(exc).__name__})") from exc
                self._nap(wait)

    def _users(self, logins: list[str]) -> list[dict[str, Any]]:
        """Channels by name. If one name spoils a request, the rest still count."""
        try:
            return self._patiently(lambda: self.twitch.users(logins=logins))
        except TwitchError as exc:
            if not str(exc).startswith("400"):
                raise
            if len(logins) == 1:
                return []
            half = len(logins) // 2
            return self._users(logins[:half]) + self._users(logins[half:])

    @property
    def twitch(self) -> Any:
        if self._client is None:
            self._client = self._make()
        return self._client

    # -- who, and when

    def refresh_roster(self, go: Callable[[], None]) -> None:
        """Channels from Twitch's lists of past Valorant broadcasts.

        Each list stops at 500, so it is asked for every language, over
        several stretches of time, in every order there is.
        """
        if time.time() - self.index.note("roster") < ROSTER_EVERY_S:
            return
        game = self._patiently(self.twitch.game_id)
        if not game:
            raise Unavailable("Twitch didn't answer")
        skip, worked, last = SKIP.get(self.region, set()), 0, None
        for language in LANGUAGES:
            if language in skip:
                continue
            for period, sort in LISTS:
                go()
                note = f"roster:{language}:{period}:{sort}"
                if time.time() - self.index.note(note) < ROSTER_EVERY_S:
                    worked += 1
                    continue            # done before something interrupted it
                rows = []

                def fetch() -> None:
                    rows.clear()
                    for row in self.twitch._paginate("/videos", {
                            "game_id": game, "type": "archive", "language": language,
                            "period": period, "sort": sort}, limit=500):
                        rows.append(row)
                        if len(rows) % 100 == 0:
                            self._nap(PER_REQUEST_S)
                try:
                    self._patiently(fetch)
                    worked += 1
                except TwitchError as exc:
                    last = exc          # one language Twitch doesn't take, or one bad page
                rows = [r for r in rows if r.get("user_id") and r.get("id")]
                self.index.add_channels((r["user_id"], r.get("user_login") or "", r.get("user_name") or "") for r in rows)
                self.index.add_vods(_vod(r["id"], r["user_id"], r.get("title") or "", to_epoch(r.get("created_at")),
                                         parse_duration(r.get("duration"))) for r in rows)
                self.index.set_note(note, time.time())
        if not worked:
            raise Unavailable(f"Twitch wouldn't list broadcasts: {last}")
        self.index.set_note("roster", time.time())
        self.index.prune()
        log.info("know %d Valorant channels", self.index.channels())

    def refresh_vods(self, go: Callable[[], None], since: float, say: Callable[[str], None]) -> None:
        """What every channel has saved, asked again only once there is a newer match."""
        waiting = self.index.worth_listing(min(since, time.time() - LIST_EVERY_S))
        failed = 0
        for n, channel in enumerate(waiting):
            go()
            if n % 25 == 0:
                say(f"Listing streams, {n:,} of {len(waiting):,}")
            began = time.time()
            try:
                self.index.add_vods(self._patiently(lambda: self.twitch.videos(channel, limit=100)))
                self.index.mark_listed(channel)
                failed = 0
            except TwitchError as exc:
                if "400" in str(exc)[:4] or "404" in str(exc)[:4]:
                    self.index.mark_listed(channel)     # closed or renamed
                    continue
                failed += 1
                if failed >= 5:
                    raise Unavailable(str(exc)) from exc
            self._nap(max(0.0, PER_REQUEST_S - (time.time() - began)))

    # -- looking

    def _read(self, reader: Any, path: Path | None, channel: str) -> Hud | None:
        from PIL import Image

        if path is None:
            return None
        try:
            with Image.open(path) as image:
                hud = reader.read(strip(image), self._places.get(channel))
        except (OSError, ValueError):
            hud = None
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        if hud is not None:
            self._places[channel] = hud.place
        return hud

    def examine(self, reader: Any, line: Timeline, vod: Vod, go: Callable[[], None],
                *, patient: bool = False) -> tuple[Fit, povs.Proof] | None:
        """Is this broadcast of this match? One frame settles it for most."""
        rounds = sorted(r for r in line.starts if r
                        and 0 <= line.zero - vod.created_epoch + line.starts[r] <= vod.duration_s - 60)
        if len(rounds) < povs.ROUNDS_NEEDED:
            return None
        readings: list[Reading] = []
        exact: list[tuple[bool, float]] = []        # which side, and the delay a clock implies
        tried: set[tuple[int, int]] = set()
        order = {score: i for i, score in enumerate(line.spans)}
        found = None
        # Staggered, so a stream that lags by the wrong amount can't have every
        # look land in a buy phase, where the clock says nothing. The last few
        # are only for a stream that fits but hasn't shown a clock yet.
        looks = [(part, 25 + 20 * i) for i, part in enumerate((*PROBES, 0.5, 0.7) if patient else PROBES)]
        for n, (part, into) in enumerate([*looks, (0.45, 85), (0.55, 120), (0.65, 155)]):
            if n >= len(looks) and (found is None or not found.worth_opening):
                break
            r = rounds[min(len(rounds) - 1, int(part * len(rounds)))]
            if (r, into) in tried:
                continue
            tried.add((r, into))
            go()
            at, path = self.eyes.glance(vod.id, line.zero - vod.created_epoch + line.starts[r] + into)
            hud = self._read(reader, path, vod.channel_id)
            if hud is None:
                continue
            when = vod.created_epoch + at
            readings.append(Reading(int(when), 5, hud.left, hud.right))
            found = povs.fit(readings, line)
            if hud.clock is not None and hud.clock > 45:
                for same in (True, False):
                    shown = order.get((hud.left, hud.right) if same else (hud.right, hud.left))
                    if shown in line.starts:
                        exact.append((same, when - line.zero - line.starts[shown] - calibrate.ROUND_TIMER_S + hud.clock))
            if found.against >= (2 if patient else 1) and not found.agree:
                return None
            if found.agree >= 2 and exact:
                break
        if found is None or not found.worth_opening:
            return None

        def look(at: float) -> Hud | None:
            go()
            return self._read(reader, self.eyes.frame(vod.id, at), vod.channel_id)

        # A clock gives the delay to the second, if it belongs to the side and
        # round it seems to. Try the best supported first, then `fit`'s guess.
        def backing(side: bool, delay: float) -> int:
            return sum(s == side and abs(d - delay) < 15 for s, d in exact)

        guesses: list[Fit] = []
        for side, delay in sorted(exact, key=lambda x: -backing(*x)):
            if -60 <= delay <= povs.MAX_DELAY_S and not any(
                    g.same_team == side and abs(g.delay - delay) < 15 for g in guesses):
                guesses.append(Fit(delay, side, found.agree, found.against, found.scores))
        for guess in [*guesses[:2], found]:
            proof = povs.prove(line, guess, vod.created_epoch, vod.duration_s, look)
            if proof.certain:
                return guess, proof
        return None

    def match(self, db_path: Path, line: Timeline, broadcasts: list[Vod], go: Callable[[], None],
              step: Callable[[int, int], None], *, patient: bool = False,
              how: Callable[[str], str] = lambda channel: "by searching saved streams", finish: bool = False) -> int:
        """Look at each broadcast. Returns how many were of this match.

        `finish` sees it through even when the app would like to restart.
        """
        account, found, done = db_path.stem, 0, 0
        self.eyes.fresh()
        batches = [broadcasts[i:i + BATCH] for i in range(0, len(broadcasts), BATCH)]
        workers = max(1, self._workers())

        def enough() -> bool:
            return not finish and self.enough()

        def one(job: tuple[int, Vod]) -> tuple[Vod, Any]:
            n, vod = job
            if enough():
                return vod, UNSEEN
            try:
                return vod, self.examine(self.readers[n % len(self.readers)], line, vod, go, patient=patient)
            except Stopped:
                raise
            except Exception:       # one odd broadcast must not end the search
                log.exception("couldn't check broadcast %s", vod.id)
                self.failed += 1
                return vod, None

        # Opening a batch takes far longer than looking at it, so the next
        # few are opened while this one is being looked at.
        ahead = OPENERS if workers > 1 else 1
        with (ThreadPoolExecutor(max_workers=ahead, thread_name_prefix="opening") as openers,
              ThreadPoolExecutor(max_workers=workers, thread_name_prefix="lookback") as pool):
            opening: dict[int, Any] = {}
            try:
                for i, batch in enumerate(batches):
                    go()
                    if enough():
                        raise Stopped
                    for k in range(i, min(i + ahead, len(batches))):
                        if k not in opening:
                            opening[k] = openers.submit(self.eyes.prepare, [v.id for v in batches[k]])
                    late = opening[i].result() or set()
                    self.failed += len(late)        # not marked as looked at, so the next search tries again
                    done += len(late)
                    for vod, hit in pool.map(one, enumerate([v for v in batch if v.id not in late])):
                        if hit is UNSEEN:
                            continue
                        done += 1
                        self.checked += 1
                        step(done, len(broadcasts))
                        if hit:
                            with db.session(db_path) as conn:
                                povs._write(conn, line, vod.channel_id, *self.index.channel(vod.channel_id), vod, *hit)
                            found += 1
                            log.info("%s: a stream found %s, %d rounds agreed", line.match_id[:8], how(vod.channel_id), hit[1].rounds)
                        self.index.mark_looked(account, line.match_id, vod.id)
                if enough():
                    raise Stopped
            finally:
                for waiting in opening.values():
                    waiting.cancel()
        return found

    # -- the quick way: people named like somebody in the match

    def named(self, paths: list[Path], since: float, go: Callable[[], None], say: Callable[[str], None]) -> int:
        """Check channels called something like a player, by the score.

        The scanner tries names too, but only believes one if it can read the
        lobby off the screen or the title mentions Valorant. Plenty of real
        ones fail both. The score doesn't care what the title says.
        """
        now = time.time()
        waiting = []
        company = self._company(paths)
        for path in paths:
            for line, known in self._matches(path, since, settle=NAMED_SETTLE_S, sure=True):
                last = self.index.note(f"named:{path.stem}:{line.match_id}")
                due = not last or (now - last > NAMED_AGAIN_S and now - line.started < 2 * 86400)
                before = self._met_before(path, line, company) - known - self.index.met(path.stem, line.match_id)
                if due or before:
                    waiting.append((line, known, path, due, before))
        found = 0
        for n, (line, known, path, due, met) in enumerate(sorted(waiting, key=lambda x: x[0].started, reverse=True), 1):
            self._pause(go)
            say(f"Checking players' names, match {n} of {len(waiting)}")
            with db.session(path) as conn:
                names = [r["name"] for r in conn.execute(
                    "SELECT name FROM match_player WHERE match_id = ? AND is_me = 0 AND name <> ''", (line.match_id,))] if due else []
                before = {r["channel_id"]: r["channel_login"] for r in conn.execute(
                    "SELECT channel_id, channel_login FROM encounter WHERE match_id = ? AND verdict <> 'confirmed'",
                    (line.match_id,))} if due else {}
            people = {i: (login, login) for i, login in before.items()}
            people.update((i, self.index.channel(i)) for i in met)
            logins = sorted({x for name in names for x in guesses(name)})
            for i in range(0, len(logins), 100):
                for row in self._users(logins[i:i + 100]):
                    people[row["id"]] = (row.get("login") or "", row.get("display_name") or "")
            for channel, login, name in self.index.like(names):
                people[channel] = (login, name)
            people = {i: p for i, p in people.items() if i not in known}
            self.index.add_channels((i, *p) for i, p in people.items() if p[0])
            stale = set(self.index.unlisted_since(line.zero + line.length + NAMED_SETTLE_S))
            for channel in people:
                if channel in stale or (due and now - line.started < 2 * 86400):
                    self._pause(go)
                    try:
                        self.index.add_vods(self._patiently(lambda: self.twitch.videos(channel, limit=100)))
                        self.index.mark_listed(channel)
                    except TwitchError as exc:
                        log.info("no broadcasts listed for one channel: %s", exc)
                    self._nap(PER_REQUEST_S)
            seen = self.index.looked(path.stem, line.match_id)
            broadcasts = [v for channel in people for v in self.index.during(line, channel) if v.id not in seen]
            found += self.match(path, line, broadcasts, go, lambda *_: None, patient=True,
                                how=lambda c, met=met: "by having met them before" if c in met else "by name")
            self.index.mark_met(path.stem, line.match_id, met)
            if due:
                self.index.set_note(f"named:{path.stem}:{line.match_id}", time.time())
        return found

    def _pause(self, go: Callable[[], None]) -> None:
        """A place where stopping loses nothing."""
        go()
        if self.enough():
            raise Stopped

    @staticmethod
    def _company(paths: list[Path]) -> dict[str, set[str]]:
        """Player -> channels that were on their side in some match.

        The score proves which team a streamer was on, not which player they
        were. But they were one of the five, so if any of those turn up again
        the channel is worth a look, whatever it's called.
        """
        out: dict[str, set[str]] = {}
        for path in paths:
            if not path.exists():
                continue
            with db.session(path) as conn:
                for row in conn.execute(
                        "SELECT p.puuid, e.channel_id FROM encounter e JOIN match_player p ON p.match_id = e.match_id"
                        " AND p.team = e.their_team AND p.is_me = 0 WHERE e.verdict = 'confirmed'"
                        " AND (e.puuid LIKE 'scoreboard:%' OR p.puuid = e.puuid)"):
                    out.setdefault(row["puuid"], set()).add(row["channel_id"])
        return out

    @staticmethod
    def _met_before(path: Path, line: Timeline, company: dict[str, set[str]]) -> set[str]:
        with db.session(path) as conn:
            players = [r["puuid"] for r in conn.execute(
                "SELECT puuid FROM match_player WHERE match_id = ? AND is_me = 0", (line.match_id,))]
        return set().union(*(company.get(p, ()) for p in players))

    # -- the matches played while the live streams were being watched

    def undecided(self, paths: list[Path], since: float, go: Callable[[], None], say: Callable[[str], None]) -> int:
        """Open only the streams whose live pictures didn't settle it."""
        todo = []
        for path in paths:
            sifted = self.index.sifted(path.stem)
            for line, known in self._matches(path, since, settle=NAMED_SETTLE_S):
                if line.match_id in sifted:
                    left = {c: r for c, r in self.index.undecided(path.stem, line.match_id).items() if c not in known}
                    todo.append((line, path, left))
        todo.sort(key=lambda x: x[0].started, reverse=True)
        found = 0
        for line, path, left in todo:
            stale = set(self.index.unlisted_since(line.zero + line.length + 300)) & set(left)
            for n, channel in enumerate(sorted(stale, key=lambda c: -left[c])):
                self._pause(go)
                if n % 25 == 0:
                    say(f"Listing the streams left from your last match, {n} of {len(stale)}" if line is todo[0][0]
                        else f"Listing the streams left from an earlier match, {n} of {len(stale)}")
                try:
                    self.index.add_vods(self._patiently(lambda: self.twitch.videos(channel, limit=100)))
                except TwitchError as exc:
                    if str(exc)[:3] not in ("400", "404"):
                        raise
                self.index.mark_listed(channel)
                self._nap(PER_REQUEST_S)
            seen = self.index.looked(path.stem, line.match_id)
            broadcasts = sorted((v for v in self.index.during(line) if v.channel_id in left and v.id not in seen),
                                key=lambda v: -left[v.channel_id])
            if not broadcasts:
                continue
            began, before = time.time(), self.checked
            # Ones with a picture that agreed deserve more than a glance.
            likely = [v for v in broadcasts if left[v.channel_id] >= 10]
            rest = [v for v in broadcasts if left[v.channel_id] < 10]
            for part, patient in ((likely, True), (rest, False)):
                start = len(likely) if part is rest else 0
                found += self.match(path, line, part, go, lambda i, _, start=start: say(
                    f"Checking streams the live pictures left open ({start + i} of {len(broadcasts)})"),
                    patient=patient, how=lambda c: "in what the live pictures left open")
            log.info("%s: opened %d stream(s) the live pictures left open, in %d s",
                     line.match_id[:8], self.checked - before, time.time() - began)
        return found

    def _matches(self, db_path: Path, since: float, *, settle: float | None = None, sure: bool = False) -> list[tuple[Timeline, set[str]]]:
        """Finished matches, newest first, with the channels already found in each."""
        if not db_path.exists():
            return []
        settle = SETTLE_S if settle is None else settle
        out = []
        with db.session(db_path) as conn:
            for row in conn.execute("SELECT id FROM match WHERE started_at_epoch >= ? ORDER BY started_at_epoch DESC",
                                    (int(since),)).fetchall():
                line = povs.timeline(conn, row["id"])
                if line is None or line.zero + line.length + settle > time.time():
                    continue
                known = {r["channel_id"] for r in conn.execute(
                    "SELECT channel_id FROM encounter WHERE match_id = ? AND verdict IN ('confirmed', ?)",
                    (row["id"], "confirmed" if sure else "likely"))}
                if sure:        # his word settles whose match it is, not where it starts
                    known -= self._untimed(conn, row["id"])
                out.append((line, known))
        return out

    @staticmethod
    def _untimed(conn, match_id: str) -> set[str]:
        """Channels the user vouched for, whose timing is still a guess."""
        return {r["channel_id"] for r in conn.execute(
            "SELECT e.channel_id FROM encounter e LEFT JOIN match_vod_offset o ON o.match_id = e.match_id AND o.vod_id = e.vod_id"
            " WHERE e.match_id = ? AND e.evidence LIKE '%\"said_yes\": true%' AND COALESCE(o.method, '') <> 'measured'", (match_id,))}

    def run(self, paths: list[Path], since: float, go: Callable[[], None], say: Callable[[str], None]) -> int:
        """Everything not yet looked at, for every account. Returns streams found."""
        self.checked = self.failed = 0
        self.matches = sum(len(self._matches(path, since, settle=NAMED_SETTLE_S)) for path in paths)
        found = self.named(paths, since, go, say)
        log.info("names: %d stream(s) checked, %d found, in %d match(es)", self.checked, found, self.matches)
        found += self.undecided(paths, since, go, say)
        # From here on, only matches nobody was watching live streams during.
        waiting = sorted(((line, known, path) for path in paths for line, known in self._matches(path, since)
                          if line.match_id not in self.index.sifted(path.stem)),
                         key=lambda x: x[0].started, reverse=True)
        if not waiting:
            return found
        say("Finding out who streams Valorant")
        self.refresh_roster(lambda: self._pause(go))
        self.refresh_vods(lambda: self._pause(go), waiting[0][0].zero + waiting[0][0].length + SETTLE_S, say)
        todo = []
        for line, known, path in waiting:
            seen = self.index.looked(path.stem, line.match_id)
            broadcasts = [v for v in self.index.during(line) if v.id not in seen and v.channel_id not in known]
            if broadcasts:
                todo.append((line, path, broadcasts))
        for n, (line, path, broadcasts) in enumerate(todo, 1):
            say(f"Searching saved streams, match {n} of {len(todo)}")
            began, before = time.time(), self.checked
            found += self.match(path, line, broadcasts, go,
                                lambda i, of, n=n: say(f"Searching saved streams, match {n} of {len(todo)} ({i} of {of} checked)"))
            log.info("%s: %d stream(s) checked in %d min", line.match_id[:8], self.checked - before, (time.time() - began) / 60)
        log.info("saved streams: %d checked, %d failed, %d found", self.checked, self.failed, found)
        return found

    def channel(self, login: str, paths: list[Path], since: float, go: Callable[[], None],
                say: Callable[[str], None]) -> str:
        """One named streamer against every match. Returns what to tell the user."""
        login = login.strip().lower().removeprefix("https://").removeprefix("www.").removeprefix("twitch.tv/").strip("/@ ")
        if not LOGIN.match(login):
            raise ValueError("Type a Twitch name, like the end of their twitch.tv address.")
        rows = self._users([login])
        if not rows:
            return f"Twitch has no channel called {login}."
        who, name = rows[0]["id"], rows[0].get("display_name") or login
        self.index.add_channels([(who, login, name)])
        self.index.add_vods(self._patiently(lambda: self.twitch.videos(who, limit=100)))
        self.index.mark_listed(who)
        jobs = already = vouched = 0
        failed = self.failed
        found = 0
        matches = [(line, known, path) for path in paths for line, known in self._matches(path, since, settle=NAMED_SETTLE_S, sure=True)]
        for line, known, path in matches:
            broadcasts = self.index.during(line, who)
            if not broadcasts:
                continue
            if who in known:
                already += 1
                continue
            jobs += 1
            say(f"Checking {name}, match {jobs}")
            hit = min(1, self.match(path, line, broadcasts, go, lambda *_: None, patient=True,
                                    how=lambda c: "by asking about them", finish=True))
            found += hit
            if not hit:
                with db.session(path) as conn:
                    vouched += who in self._untimed(conn, line.match_id)
        if found:
            return f"Found {name} in {found} match{'' if found == 1 else 'es'}."
        if self.failed > failed:
            return f"Twitch was too slow to open some of {name}'s streams. Try again in a few minutes."
        if vouched:
            return f"Couldn't read the exact timing from {name}'s stream, so the times stay estimated."
        if already:
            return f"{name} is already in your list. Nothing new."
        if not jobs:
            return f"{name} has no saved stream from when you were playing."
        return f"{name} was live during {jobs} of your matches, but wasn't in {'it' if jobs == 1 else 'them'}."
