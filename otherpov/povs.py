"""Finding streamers by their scoreboard instead of their name.

The scanner this app is built on starts from the players: is there a channel
called something like this Riot ID? Anybody who streams under another name is
missed. This starts from the streams.

`Recorder` keeps the scoreboard strip from the preview Twitch makes of every
live Valorant stream. It reads none of them.

Once a match has ended and HenrikDev lists it, `find` lays each stream's strips along the match and
asks whether one steady delay explains them: 3-2, then 5-4, then 9-7, at the
moments the match really had those scores. The few that fit are then checked
in the saved broadcast, where both the score and the round clock have to agree
in several rounds. Only that second check puts anything on the page.
"""

from __future__ import annotations

import io
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field, replace
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from clipsvalorant import calibrate, db, resolve
from clipsvalorant.cancel import CancelToken
from clipsvalorant.twitch import TwitchClient

from .scoreboard import BOTTOM, Hud, ScoreReader, pack, strip, unpack

log = logging.getLogger(__name__)

SWEEP_S = 300                       # Twitch redraws a preview about this often
SIZE = (854, 480)
TOP_BYTES = 16 * 1024               # of a preview: the scoreboard is in the first tenth of the picture
SLOW_SWEEP_S = 600                  # half the data, and a few more streamers missed
KEEP_S = 12 * 3600
SETTLE_S = 360                      # after a match ends, for its last previews to arrive
MAX_DELAY_S = 600                   # how far behind the game a stream may be
UNSURE_S = 330                      # age of a preview that doesn't say its age
CHECK_AT_MOST = 12                  # broadcasts opened for one match
BLIND = 4                           # pictures without one scoreboard between them: the broadcast has none either
ROUNDS_NEEDED = 4                   # rounds that must agree in the broadcast
CLOCK_SLACK_S = 6

# Languages left out, by the region the player is on. Only ones whose streamers
# are on another continent's servers: a wrong guess here is a streamer missed.
EAST = {"ko", "ja", "zh", "zh-hk", "zh-tw", "th", "vi", "id", "ms", "tl"}
SKIP = {
    "eu": EAST,
    "na": EAST | {"ru", "uk", "tr", "pl", "cs", "sk", "hu", "ro", "bg", "el", "fi", "sv", "da", "no"},
    "ap": {"de", "fr", "it", "pl", "cs", "sk", "hu", "ro", "bg", "el", "fi", "sv", "da", "no", "tr", "uk"},
}
SKIP["latam"] = SKIP["br"] = SKIP["na"]
SKIP["kr"] = SKIP["ap"] | {"es", "pt", "ru", "th", "vi", "id", "tl"}


# ------------------------------------------------------------- what was kept

SCHEMA = """
CREATE TABLE IF NOT EXISTS strip (
    channel_id TEXT NOT NULL, taken INTEGER NOT NULL, slack INTEGER NOT NULL,
    image BLOB NOT NULL, PRIMARY KEY (channel_id, taken)
);
CREATE INDEX IF NOT EXISTS strip_taken ON strip (taken);
CREATE TABLE IF NOT EXISTS channel (id TEXT PRIMARY KEY, login TEXT NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sweep (began INTEGER PRIMARY KEY, ended INTEGER NOT NULL, streams INTEGER NOT NULL, answered INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reading (
    channel_id TEXT NOT NULL, taken INTEGER NOT NULL, home INTEGER, away INTEGER, clock INTEGER, row REAL, spread REAL,
    PRIMARY KEY (channel_id, taken)
);
CREATE TABLE IF NOT EXISTS done (match_id TEXT NOT NULL, account TEXT NOT NULL, PRIMARY KEY (match_id, account));
"""


class Store:
    """The strips, in a file of their own that is emptied as it is used."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as conn:
            conn.executescript(SCHEMA)

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=20)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        return conn

    def add(self, channel: tuple[str, str, str], taken: int, slack: int, image: bytes) -> bool:
        with closing(self._open()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO channel VALUES (?,?,?)", channel)
            return conn.execute("INSERT OR IGNORE INTO strip VALUES (?,?,?,?)",
                                (channel[0], taken, slack, image)).rowcount > 0

    def times(self, start: int, end: int) -> dict[str, list[tuple[int, int]]]:
        out: dict[str, list[tuple[int, int]]] = {}
        with closing(self._open()) as conn:
            for cid, taken, slack in conn.execute(
                    "SELECT channel_id, taken, slack FROM strip WHERE taken BETWEEN ? AND ? ORDER BY taken",
                    (start, end)):
                out.setdefault(cid, []).append((taken, slack))
        return out

    def image(self, channel_id: str, taken: int) -> bytes | None:
        with closing(self._open()) as conn:
            row = conn.execute("SELECT image FROM strip WHERE channel_id = ? AND taken = ?",
                               (channel_id, taken)).fetchone()
        return row[0] if row else None

    def channel(self, channel_id: str) -> tuple[str, str]:
        with closing(self._open()) as conn:
            row = conn.execute("SELECT login, name FROM channel WHERE id = ?", (channel_id,)).fetchone()
        return (row[0], row[1]) if row else ("", "")

    def count(self) -> int:
        with closing(self._open()) as conn:
            return conn.execute("SELECT COUNT(*) FROM strip").fetchone()[0]

    def is_done(self, match_id: str, account: str) -> bool:
        with closing(self._open()) as conn:
            return conn.execute("SELECT 1 FROM done WHERE match_id = ? AND account = ?",
                                (match_id, account)).fetchone() is not None

    def mark_done(self, match_id: str, account: str) -> None:
        with closing(self._open()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO done VALUES (?,?)", (match_id, account))

    # Each picture is read once, whoever's match it is being read for.

    def readings(self, start: float, end: float) -> dict[tuple[str, int], Hud | None]:
        with closing(self._open()) as conn:
            return {(cid, taken): None if home is None else Hud(home, away, clock, (row, spread))
                    for cid, taken, home, away, clock, row, spread in conn.execute(
                        "SELECT * FROM reading WHERE taken BETWEEN ? AND ?", (int(start), int(end)))}

    def add_readings(self, found: dict[tuple[str, int], Hud | None]) -> None:
        with closing(self._open()) as conn, conn:
            conn.executemany("INSERT OR REPLACE INTO reading VALUES (?,?,?,?,?,?,?)", [
                (*key, *((h.left, h.right, h.clock, *h.place) if h else (None,) * 5)) for key, h in found.items()])

    def add_sweep(self, began: float, ended: float, streams: int, answered: int) -> None:
        with closing(self._open()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO sweep VALUES (?,?,?,?)", (int(began), int(ended), streams, answered))

    def last_sweep(self) -> int:
        with closing(self._open()) as conn:
            return conn.execute("SELECT MAX(began) FROM sweep").fetchone()[0] or 0

    def watched(self, line: Timeline) -> bool:
        """Were the live streams being looked at while this match was on?

        Only then does a stream not being here mean it wasn't live.
        """
        with closing(self._open()) as conn:
            whole = [r[0] for r in conn.execute(
                "SELECT began FROM sweep WHERE ended > ? AND began < ? AND streams > 0 AND answered >= 0.8 * streams",
                (int(line.zero + 60), int(line.zero + line.length)))]
        return len(whole) >= 2 and any(line.zero - 300 <= b <= line.zero + 0.7 * line.length for b in whole)

    def purge(self, before: float) -> None:
        with closing(self._open()) as conn:
            with conn:
                conn.execute("DELETE FROM reading WHERE taken < ?", (int(before),))
                conn.execute("DELETE FROM sweep WHERE ended < ?", (int(before),))
                conn.execute("DELETE FROM strip WHERE taken < ?", (int(before),))
                conn.execute("DELETE FROM channel WHERE id NOT IN (SELECT channel_id FROM strip)")
            conn.execute("PRAGMA incremental_vacuum")


# ------------------------------------------------------------- as streams go by

class Recorder:
    """Keeps strips for as long as `go` says so. Reads nothing."""

    def __init__(self, store: Store, client_id: str, secret: str, region: str,
                 *, seen: Callable[[Any], None] = lambda rows: None,
                 twitch: Callable[[], Any] | None = None, http: httpx.Client | None = None) -> None:
        self.store = store
        self.region = region
        self._seen = seen           # told who streams Valorant, for `lookback`
        self.streams = 0
        self.busy = False           # part way round
        self._whole = 0             # partial downloads that didn't work, in a row
        self.error = ""
        self._twitch = twitch or (lambda: TwitchClient(client_id, secret))
        self._http = http or httpx.Client(timeout=15, follow_redirects=False)
        self._client: Any = None
        self._game: str | None = None

    def run(self, go: Callable[[], bool], nap: Callable[[float], Any], every: Callable[[], int],
            more: Callable[[], bool] = lambda: True) -> None:
        """Round after round. `more` turning false lets one finish but not another start."""
        began = self.store.last_sweep()         # after a restart, when the next is due
        while go():
            while go() and (not more() or 0 <= time.time() - began < every()):
                nap(2)
            if not go():
                break
            began, self.busy = time.time(), True
            try:
                self.sweep(go, nap, every() * 0.9)
            finally:
                self.busy = False
        self.streams = 0

    def sweep(self, go: Callable[[], bool], nap: Callable[[float], Any], spread_s: float = SWEEP_S * 0.9) -> int:
        """One picture of every stream, spread out so it never fills the line."""
        try:
            if self._client is None:
                self._client = self._twitch()
            self._game = self._game or self._client.game_id()
            rows = self._client.streams_in_game(self._game) if self._game else []
            self.error = ""
        except Exception as exc:
            log.warning("could not list live streams: %s", exc)
            self._client, self.error = None, "Twitch didn't answer"
            return 0
        skip = SKIP.get(self.region, set())
        streams = list({r["user_id"]: r for r in rows
                        if r.get("user_id") and r.get("thumbnail_url")
                        and str(r.get("language") or "").lower() not in skip}.values())
        self.streams = len(streams)
        if not streams:
            return 0
        self._seen((str(r["user_id"]), str(r.get("user_login") or ""), str(r.get("user_name") or "")) for r in streams)
        self.store.purge(time.time() - KEEP_S)
        began, kept, answered, whole = time.time(), 0, 0, True
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="preview") as pool:
            jobs = []
            for i, row in enumerate(streams):
                wait = began + spread_s * i / len(streams) - time.time()
                if wait > 0:
                    nap(wait)
                if not go():
                    whole = False
                    break
                jobs.append(pool.submit(self._keep, row))
            for job in jobs:
                kept += job.result() == 2
                answered += job.result() > 0
        if whole:
            self.store.add_sweep(began, time.time(), len(streams), answered)
        log.info("kept %d scoreboard strip(s) from %d live stream(s)", kept, len(streams))
        return kept

    def _keep(self, row: dict[str, Any]) -> int:
        """2 for a new picture, 1 for one already had, 0 for none."""
        url = str(row["thumbnail_url"]).replace("{width}", str(SIZE[0])).replace("{height}", str(SIZE[1]))
        try:
            got = self._top(url) if self._whole < 20 else None
            if got is None:
                got = self._picture(url, {})
            if got is None:
                return 0
            header, picture = got
            taken, slack = _taken(header, time.time())
            image = pack(strip(picture))
        except (httpx.HTTPError, OSError, ValueError):
            return 0
        return 1 + self.store.add(
            (str(row["user_id"]), str(row.get("user_login") or ""), str(row.get("user_name") or "")),
            taken, slack, image)

    def _picture(self, url: str, headers: dict[str, str]) -> tuple[str | None, Any] | None:
        from PIL import Image

        resp = self._http.get(url, headers=headers)
        if resp.status_code not in (200, 206) or not resp.headers.get("content-type", "").startswith("image/"):
            return None
        body = resp.content
        if resp.status_code == 206 and len(body) >= TOP_BYTES:
            body = body.rstrip(b"\xff") + b"\xff\xd9"       # an ending, so what is there can be opened
        return resp.headers.get("last-modified"), Image.open(io.BytesIO(body))

    def _top(self, url: str) -> tuple[str | None, Any] | None:
        """Only the start of the file, which is the top of the picture.

        A quarter of the download. None if it wouldn't do, and after enough of
        those in a row the whole file is fetched from then on.
        """
        got = self._picture(url, {"Range": f"bytes=0-{TOP_BYTES - 1}"})
        if got is None:
            return None         # offline since, most likely: asking for all of it settles that
        header, picture = got
        try:
            if not picture.info.get("progressive") and _reaches(picture):
                self._whole = 0
                return header, picture
        except (OSError, ValueError):
            pass
        self._whole += 1
        return None


def _reaches(picture: Any) -> bool:
    """Is all of the part that's kept there?

    What is missing from a JPEG comes out mid grey, and it is stored in rows
    of blocks. So if any of the next row arrived, everything above it did.
    Its first few lines don't count: colour bleeds into them from above.
    """
    width, height = picture.size
    top = -(-round(height * BOTTOM) // 16) * 16
    below = picture.convert("RGB").crop((0, top + 4, width, min(height, top + 16)))
    return any((lo, hi) != (128, 128) for lo, hi in below.getextrema())


def _taken(header: str | None, now: float) -> tuple[int, int]:
    """When a preview was drawn, and how many seconds earlier it might be."""
    if header:
        try:
            when = parsedate_to_datetime(header).timestamp()
            if 0 <= now - when < 1800:
                return int(when), 20
        except (TypeError, ValueError):
            pass
    return int(now), UNSURE_S


# ------------------------------------------------------------ the shape of a match

@dataclass(frozen=True)
class Timeline:
    """When a match had each score, in seconds from the map loading."""

    match_id: str
    started: int                    # as Riot stamps it, before agent select
    starts: dict[int, float]        # barriers down, by round
    spans: dict[tuple[int, int], tuple[float, float]]   # (mine, theirs) -> from, to
    length: float

    @property
    def zero(self) -> float:
        """The map loading, as a time of day. Good to about half a minute."""
        return self.started + calibrate.FALLBACK_SHIFT_S


def timeline(conn: sqlite3.Connection, match_id: str) -> Timeline | None:
    row = conn.execute("SELECT started_at_epoch FROM match WHERE id = ?", (match_id,)).fetchone()
    me = conn.execute("SELECT team FROM match_player WHERE match_id = ? AND is_me = 1", (match_id,)).fetchone()
    if row is None or me is None or not me["team"]:
        return None
    starts: dict[int, float] = {}
    ends: dict[int, float] = {}
    for k in conn.execute("SELECT round, time_in_match_ms AS at, time_in_round_ms AS into_round FROM kill "
                          "WHERE match_id = ? ORDER BY time_in_match_ms", (match_id,)):
        if k["into_round"] is not None:
            starts.setdefault(k["round"], (k["at"] - k["into_round"]) / 1000)
        ends[k["round"]] = k["at"] / 1000
    winners = {r["round"]: r["winning_team"] for r in conn.execute(
        "SELECT round, winning_team FROM round WHERE match_id = ? ORDER BY round", (match_id,))}
    if len(starts) < 5 or not winners or any(not w for w in winners.values()):
        return None
    mine = theirs = 0
    spans: dict[tuple[int, int], tuple[float, float]] = {}
    last = max(winners)
    for r in range(last + 1):
        if r not in winners:
            return None
        # A score shows from somewhere after the last kill of the round before
        # until somewhere before this round's own barriers would next fall.
        since = ends.get(r - 1, starts.get(r, 0) - 60) if r else -90.0
        until = starts.get(r + 1, ends.get(r, since) + 45) - 15
        spans[(mine, theirs)] = (since, max(until, since))
        if winners[r] == me["team"]:
            mine += 1
        else:
            theirs += 1
    end = ends.get(last, 0.0)
    spans[(mine, theirs)] = (end, end + 60)
    return Timeline(match_id, int(row["started_at_epoch"]), starts, spans, end)


@dataclass(frozen=True)
class Reading:
    taken: int
    slack: int
    left: int
    right: int


@dataclass(frozen=True)
class Fit:
    delay: float
    same_team: bool
    agree: int
    against: int
    scores: int

    @property
    def rank(self) -> tuple[int, int]:
        return (self.agree - 3 * self.against, self.scores)

    @property
    def possible(self) -> bool:
        return self.against == 0 or self.agree >= 4 * self.against

    @property
    def worth_opening(self) -> bool:
        return self.possible and self.agree >= 2 and self.scores >= 2


def fit(readings: Iterable[Reading], line: Timeline) -> Fit:
    """The one delay that best explains what a stream was showing."""
    readings = list(readings)
    best: Fit | None = None
    level: list[float] = []
    for same in (True, False):
        for delay in range(-20, MAX_DELAY_S + 1, 10):
            agree, against, scores = 0, 0, set()
            for r in readings:
                newest = r.taken - line.zero - delay
                oldest = newest - r.slack
                score = (r.left, r.right) if same else (r.right, r.left)
                span = line.spans.get(score)
                # Half a minute either way, for a start time that is only
                # known that well.
                if span and oldest - 30 <= span[1] and newest + 30 >= span[0]:
                    agree += 1
                    scores.add(score)
                elif oldest > 30 and newest < line.length - 30:
                    against += 1
            found = Fit(delay, same, agree, against, len(scores))
            if best is None or found.rank > best.rank:
                best, level = found, [delay]
            elif found.rank == best.rank and same == best.same_team:
                level.append(delay)
    # Several delays usually do equally well. The middle one is closest to
    # right on average, and the broadcast settles it to the second later.
    return replace(best, delay=level[len(level) // 2])


# ------------------------------------------------------------- in the broadcast

@dataclass
class Proof:
    rounds: int = 0
    against: int = 0
    shift: float | None = None      # where the map loads, past Riot's start time
    frames: int = 0

    @property
    def certain(self) -> bool:
        return self.rounds >= ROUNDS_NEEDED and self.against * 4 <= self.rounds and self.shift is not None


def prove(line: Timeline, found: Fit, vod_created: int, vod_length: int,
          look: Callable[[float], Hud | None], *, tries: int = 14) -> Proof:
    """Look at the broadcast early in several rounds, where the clock is plain.

    The first look allows for the delay being a guess. Once a frame gives a
    score and a clock, the delay is known to the second, and every later round
    has to show its own score with the clock where it should be.
    """
    out = Proof()
    totals = {score: i for i, score in enumerate(line.spans)}   # score -> round
    order = {i: score for score, i in totals.items()}
    base = line.zero - vod_created + found.delay
    rounds = [r for r in line.starts if 0 <= base + line.starts[r] + 12 <= vod_length - 5]
    if len(rounds) < ROUNDS_NEEDED:
        return out
    # Spread across the match, late rounds first: 0-0 and 1-0 prove little.
    step = max(1, len(rounds) // 6)
    queue = sorted(rounds)[::-1][::step] + [r for r in sorted(rounds)[::-1] if r]
    votes: list[tuple[int, float]] = []
    seen: set[int] = set()
    for r in queue:
        if out.frames >= tries or out.rounds >= 6:
            break
        if r in seen:
            continue
        seen.add(r)
        middle = _middle([v for _, v in votes])
        at = (middle if middle is not None else base) + line.starts[r] + 12
        if not 0 <= at <= vod_length:
            continue
        out.frames += 1
        hud = look(at)
        if hud is None:
            continue
        score = (hud.left, hud.right) if found.same_team else (hud.right, hud.left)
        shown = totals.get(score)
        if shown is None:
            out.against += 1
            if out.against >= 3 and not votes:
                break
            continue
        if hud.clock is None or shown not in line.starts or hud.clock <= 45:
            continue    # a planted spike hides the clock, and a buy phase reuses it
        zero = at - (line.starts[shown] + calibrate.ROUND_TIMER_S - hud.clock)
        votes.append((shown, zero))
        middle = _middle([v for _, v in votes])
        near = {n for n, v in votes if abs(v - middle) <= CLOCK_SLACK_S}
        out.rounds = len(near)
        if len(votes) - len([v for _, v in votes if abs(v - middle) <= CLOCK_SLACK_S]) >= 3:
            break
        if out.rounds >= ROUNDS_NEEDED and len({order[n] for n in near}) >= ROUNDS_NEEDED:
            out.shift = _middle([v for _, v in votes if abs(v - middle) <= CLOCK_SLACK_S]) \
                + vod_created - line.started
    return out


def _middle(values: list[float]) -> float | None:
    """The value most of the others are close to."""
    if not values:
        return None
    near = max(([w for w in values if abs(w - v) <= CLOCK_SLACK_S] for v in values), key=len)
    return sorted(near)[len(near) // 2]


# ------------------------------------------------------------- once a match is over

@dataclass
class Tools:
    """What `find` reaches the outside world through. Swapped out in tests."""

    twitch: Any
    frame: Callable[[str, float], Path | None]
    readers: list[Any] = field(default_factory=list)


def waiting_for(conn: sqlite3.Connection, account: str, store: Store, since: int) -> list[Timeline]:
    """Finished matches whose live pictures haven't been gone through."""
    out = []
    for row in conn.execute("SELECT id FROM match WHERE started_at_epoch >= ? ORDER BY started_at_epoch",
                            (since,)).fetchall():
        if store.is_done(row["id"], account):
            continue
        line = timeline(conn, row["id"])
        # One that has just finished has more to go on in a few minutes.
        if line is not None and line.zero + line.length + SETTLE_S <= time.time():
            out.append(line)
    return out


def find(db_path: Path, store: Store, tools: Tools, *, since: int, say: Callable[[str], None],
         step: Callable[[int, int], None], cancel: CancelToken,
         sifted: Callable[[Timeline, int, dict[str, int]], None] | None = None) -> int:
    """Check every unchecked match there are strips for. Returns streams found.

    `sifted` is told what is left of each match: how many streams were live,
    and the ones their pictures couldn't rule out, likeliest highest.
    """
    account = db_path.stem
    with db.session(db_path) as conn:
        waiting = []
        for line in waiting_for(conn, account, store, since):
            times = store.times(int(line.zero), int(line.zero + line.length + MAX_DELAY_S))
            if any(len(t) >= 2 for t in times.values()):
                waiting.append((line, times))
        if not waiting:
            return 0
        say(f"Comparing scoreboards from live streams with {len(waiting)} match(es)...")
        read = _Memory(store, tools.readers)
        total = 0
        for n, (line, times) in enumerate(waiting):
            step(n, len(waiting))
            read.recall(line)
            try:
                found, left = _one_match(conn, line, times, read, tools, say, cancel)
            finally:
                read.write_down()
            total += found
            if sifted is not None and store.watched(line):
                sifted(line, len(times), left)
            store.mark_done(line.match_id, account)
        step(len(waiting), len(waiting))
        return total


class _Memory:
    """Reads each strip at most once, and remembers where each channel's is."""

    def __init__(self, store: Store, readers: list[Any]) -> None:
        self.store, self.readers = store, readers
        self._read: dict[tuple[str, int], Hud | None] = {}
        self._new: dict[tuple[str, int], Hud | None] = {}
        self._place: dict[str, tuple[float, float]] = {}

    def recall(self, line: Timeline) -> None:
        self._read.update(self.store.readings(line.zero, line.zero + line.length + MAX_DELAY_S))

    def write_down(self) -> None:
        new, self._new = self._new, {}
        if new:
            self.store.add_readings(new)

    def __call__(self, reader: Any, channel: str, taken: int) -> Hud | None:
        key = (channel, taken)
        if key not in self._read:
            blob = self.store.image(channel, taken)
            hud = None
            if blob:
                try:
                    hud = reader.read(unpack(blob), self._place.get(channel))
                except (OSError, ValueError):
                    hud = None
            if hud is not None:
                self._place[channel] = hud.place
            self._read[key] = self._new[key] = hud
        return self._read[key]


def ruled_out(found: Fit | None, pictures: int) -> bool:
    """Do a stream's live pictures settle that it wasn't this match?

    One wrong reading among right ones isn't enough. And a stream whose
    pictures never have a readable scoreboard won't have one in its
    broadcast, which is opened at the same size.
    """
    if found is None:
        return pictures >= BLIND
    return not found.possible and not (found.against == 1 and found.agree)


def _one_match(conn, line: Timeline, times, read: _Memory, tools: Tools,
               say: Callable[[str], None], cancel: CancelToken) -> tuple[int, dict[str, int]]:
    def judge(reader: Any, channels: list[str]) -> list[tuple[Fit | None, str]]:
        out = []
        for channel in channels:
            cancel.check()
            readings: list[Reading] = []
            found = None
            # From the middle outwards: a score of 7-6 rules out more streams
            # than 1-0 does, so most are dropped after one or two pictures.
            taken = sorted(times[channel], key=lambda t: abs(t[0] - line.zero - line.length * 0.6))
            for when, slack in taken:
                hud = read(reader, channel, when)
                if hud is None:
                    continue
                readings.append(Reading(when, slack, hud.left, hud.right))
                found = fit(readings, line)
                if found.against >= 2 and not found.possible:
                    break       # two, so one bad picture can't lose a streamer
            if not ruled_out(found, len(taken)):
                out.append((found, channel))
        return out

    readers = tools.readers
    names = list(times)
    with ThreadPoolExecutor(max_workers=len(readers), thread_name_prefix="strips") as pool:
        parts = pool.map(lambda i: judge(readers[i], names[i::len(readers)]), range(len(readers)))
        possible = [x for part in parts for x in part]
    left = {c: max(0, f.rank[0] * 10 + f.scores) if f else 0 for f, c in possible}
    log.info("%s: %d live stream(s), %d ruled out by their pictures, %d left",
             line.match_id[:8], len(times), len(times) - len(left), len(left))
    likely = sorted((x for x in possible if x[0] is not None and x[0].worth_opening),
                    key=lambda x: x[0].rank, reverse=True)
    cancel.check()

    known = {r["channel_id"] for r in conn.execute(
        "SELECT channel_id FROM encounter WHERE match_id = ? AND verdict IN ('confirmed','likely')", (line.match_id,))}
    likely = [x for x in likely if x[1] not in known][:CHECK_AT_MOST]
    end = int(line.zero + line.length)
    confirmed = unsaved = 0
    for found, channel in likely:
        cancel.check()
        login, name = read.store.channel(channel)
        try:
            vods = tools.twitch.videos(channel, limit=20)
        except Exception as exc:
            say(f"! Twitch didn't list one channel's broadcasts: {exc}")
            continue
        vod = resolve.covering_vod(vods, int(line.zero), end)
        if vod is None:
            unsaved += found.agree >= 4 and found.scores >= 3 and not found.against
            continue

        def look(at: float) -> Hud | None:
            from PIL import Image

            cancel.check()
            path = tools.frame(vod.id, at)
            if path is None:
                return None
            try:
                with Image.open(path) as image:
                    return readers[0].read(strip(image))
            except OSError:
                return None

        proof = prove(line, found, vod.created_epoch, vod.duration_s, look)
        log.info("%s: %d preview(s) agreed, %d round(s) agreed in %d frame(s), %d against",
                 line.match_id[:8], found.agree, proof.rounds, proof.frames, proof.against)
        if not proof.certain:
            continue
        _write(conn, line, channel, login, name, vod, found, proof)
        confirmed += 1
        log.info("%s: a stream found by its live pictures", line.match_id[:8])
        say("Found a stream by its scoreboard: the score and round clock matched "
            f"yours in {proof.rounds} rounds.")
    if unsaved:
        say(f"{unsaved} more looked like your match, but didn't save the stream.")
    return confirmed, left


def alike(player: str, channel: str) -> bool:
    """Newline23 and Newline23TV, but not Al and Alinity."""
    a, b = sorted((resolve.normalise(player), resolve.normalise(channel)), key=len)
    return bool(a) and (a == b or (len(a) >= 4 and b.startswith(a)) or (len(a) >= 5 and a in b))


def _who(conn, match_id: str, team: str, login: str, name: str) -> tuple[str, str] | None:
    """The one player on that team who shares the channel's name, if there is one."""
    fits = [(r["puuid"], f"{r['name']}#{r['tag']}") for r in conn.execute(
        "SELECT puuid, name, tag FROM match_player WHERE match_id = ? AND team = ? AND is_me = 0", (match_id, team))
        if r["name"] and (alike(r["name"], login) or alike(r["name"], name))]
    return fits[0] if len(fits) == 1 else None


def say_so(db_path: Path, match_id: str, login: str, yes: bool) -> bool:
    """The owner of the match settles an uncertain stream, or takes that back.

    Kept with the evidence, so later scans respect it. False if there is no
    such stream waiting for an answer.
    """
    with db.session(db_path) as conn:
        rows = conn.execute("SELECT id, evidence, verdict FROM encounter WHERE match_id = ? AND channel_login = ?"
                            " AND verdict IN ('confirmed','likely')", (match_id, login)).fetchall()
        done = False
        for row in rows:
            ev = resolve.evidence_from_row(row["evidence"]) or resolve.Evidence()
            if ev.said_yes == yes:
                done = True
                continue
            if yes and row["verdict"] == "confirmed":
                continue
            ev.said_yes = yes
            conn.execute("UPDATE encounter SET verdict = ?, confidence = ?, evidence = ? WHERE id = ?",
                         (*(("confirmed", 0.95) if yes else ("likely", 0.5)), resolve.json.dumps(ev.__dict__), row["id"]))
            done = True
        return done


def _write(conn, line: Timeline, channel: str, login: str, name: str, vod, found: Fit, proof: Proof) -> None:
    me = conn.execute("SELECT team FROM match_player WHERE match_id = ? AND is_me = 1", (line.match_id,)).fetchone()
    other = conn.execute("SELECT team FROM match_player WHERE match_id = ? AND team <> ? LIMIT 1",
                         (line.match_id, me["team"])).fetchone()
    ev = resolve.Evidence(
        vod_covers=vod.covers(line.started, int(line.zero + line.length), slack_s=resolve.VOD_SLACK_S),
        vod_overlap_s=vod.overlap_s(line.started, int(line.zero + line.length)), match_len_s=int(line.length),
        vod_title=vod.title, frames_read=proof.frames, rounds_matched=proof.rounds)
    resolve._remember_channel(conn, {"id": channel, "login": login, "display_name": name or login})
    resolve._remember_vod(conn, vod)
    now = db.utcnow()
    team = me["team"] if found.same_team else (other["team"] if other else "")
    # The score says which team, not which player. A matching name says that.
    who = _who(conn, line.match_id, team, login, name)
    if who is None:     # already listed under a name, by the name search
        row = conn.execute("SELECT puuid, riot_id FROM encounter WHERE match_id = ? AND channel_id = ? AND same_team = ?"
                           " AND verdict IN ('confirmed','likely')", (line.match_id, channel, int(found.same_team))).fetchone()
        who = (row["puuid"], row["riot_id"]) if row else None
    conn.execute("DELETE FROM encounter WHERE match_id = ? AND channel_id = ? AND puuid <> ?",
                 (line.match_id, channel, who[0] if who else f"scoreboard:{channel}"))
    conn.execute(
        "INSERT INTO encounter (match_id, puuid, riot_id, channel_id, channel_login, vod_id, their_team, same_team,"
        " confidence, verified_how, verdict, evidence, found_at, checked_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(match_id, puuid, channel_id) DO UPDATE SET vod_id = excluded.vod_id, verdict = excluded.verdict,"
        " evidence = excluded.evidence, checked_at = excluded.checked_at",
        (line.match_id, *(who or (f"scoreboard:{channel}", "")), channel, login, vod.id, team, int(found.same_team),
         0.95, "scoreboard", ev.verdict(), resolve.json.dumps(ev.__dict__), now, now))
    calibrate.store(conn, line.match_id, vod.id,
                    calibrate.Calibration(proof.shift, "measured", proof.rounds, vod.id))
    conn.commit()
