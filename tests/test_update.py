"""Stopping for an update without losing anything, and carrying on after it."""

import json
import threading
import time
from types import SimpleNamespace

import pytest

from clipsvalorant import db, web
from clipsvalorant.cancel import Cancelled
from otherpov import app as app_module
from otherpov import engine as engine_
from otherpov import lookback, povs
from otherpov.app import App
from otherpov.settings import MemoryStore, Settings

from .test_clips import needs_ffmpeg, stream, wait  # noqa: F401
from .test_lookback import Mine, World, crowd, found, looker, played, world  # noqa: F401


def until(what, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if got := what():
            return got
        time.sleep(.02)
    raise AssertionError("never happened")


class Scanner:
    """A scan of ten matches that remembers which it has done, as the real one does."""

    def __init__(self, pace=.05):
        self.done, self.pace = [], pace

    def __call__(self, cfg, job, **options):
        held = engine_._Held(job, lambda: self.engine().resting)
        try:
            held.step("ingest")
            job.token.nap(self.pace)
            held.step("resolve", done=0, total=10)
            for n in range(10):
                job.token.check()
                if n not in self.done:
                    time.sleep(self.pace)           # one match can't be cut short
                    self.done.append(n)
                held.step("resolve", done=n + 1)
            job.state = "done"
        except Cancelled:
            job.state = "cancelled"


@pytest.fixture
def start(tmp_path):
    apps = []

    def go(scanner):
        settings = Settings(tmp_path / "home", MemoryStore())
        settings.secrets.set("henrik_key", "k")
        settings.update(mode="pc", accounts=[{"riot_id": "Tester#0001", "region": "eu"}], every_hours=0, record="off")
        app = App(settings, runner=scanner)
        scanner.engine = lambda: app.engine
        apps.append(app)
        return app
    yield go
    for app in apps:
        app.stop()


def test_a_scan_stops_between_matches_and_carries_on(start):
    scanner = Scanner()
    app = start(scanner)
    job = app.engine.state.queue.submit("Tester#0001", client="127.0.0.1", days=14)
    until(lambda: len(scanner.done) >= 3)
    said = []
    resting = threading.Thread(target=app.rest, kwargs={"tick": .02})
    resting.start()
    until(lambda: app.updating)
    while resting.is_alive():
        said.append(app.updating)
        time.sleep(.005)
    assert "Updating after this match" in said and said[-1] in ("Updating now", "Updating after this match")
    before = list(scanner.done)
    assert 3 <= len(before) < 10 and job.state == "cancelled"
    code, shown = app.job(f"/api/job?ticket={job.id}", job.id)
    assert code == 200 and (shown["state"], shown["phase"]) == ("running", "paused")
    with pytest.raises(app_module.Problem, match="about to update"):
        app.search({"riot_id": "Tester#0001", "region": "eu"})
    with pytest.raises(RuntimeError, match="about to update"):
        app.engine.ask("somebody")
    app.remember(); app.stop()

    # A version that reads the note and then dies doesn't use it up.
    assert json.loads((app.settings.folder / "resume.json").read_text())["engine"]["scans"][0]["ticket"] == job.id
    again = start(scanner)
    until(lambda: len(scanner.done) == 10)
    until(lambda: not again.engine.scanning())
    assert scanner.done == list(range(10))                                  # each once, in order
    assert json.loads(again.job(f"/api/job?ticket={job.id}", job.id)[1])["state"] == "done"      # under the same ticket


def test_a_scan_that_was_stopped_or_finished_isnt_started_again(start):
    scanner = Scanner()
    app = start(scanner)
    job = app.engine.state.queue.submit("Tester#0001", days=14)
    until(lambda: len(scanner.done) == 9)
    app.rest(tick=.02)
    scanner.done[:] = range(10)
    app.engine.put_off.pop(job.id, None)        # as pressing Stop does
    app.remember(); app.stop()
    assert json.loads((app.settings.folder / "resume.json").read_text())["engine"]["scans"] == []


def test_an_old_or_broken_note_is_ignored(start, tmp_path):
    home = tmp_path / "home"; home.mkdir()
    for text in ("{", "[]", json.dumps({"at": time.time() - 90000}), json.dumps({"at": time.time(), "tries": 8}),
                 json.dumps({"at": time.time(), "engine": {"scans": [{}]}, "clips": [{}, 3, {"id": "a" * 32, "how": ["clip"]}]})):
        (home / "resume.json").write_text(text)
        app = start(Scanner())
        assert app.engine is not None and not app.engine.scanning()
        app.stop()


def test_it_doesnt_wait_for_ever(start):
    class Stuck(Scanner):
        def __call__(self, cfg, job, **options):
            job.phase = "resolve"
            until(lambda: self.engine().state._queue._closed, 60)
    app = start(Stuck())
    job = app.engine.state.queue.submit("Tester#0001", days=14)
    until(lambda: job.state == "running")
    began = time.time()
    app.rest(limit=.5, tick=.05)
    assert time.time() - began < 3
    app.remember()
    assert json.loads((app.settings.folder / "resume.json").read_text())["engine"]["scans"][0]["ticket"] == job.id


@needs_ffmpeg
@pytest.mark.parametrize("stream", ["mpegts"], indirect=True)
def test_a_clip_is_waited_for_and_one_cut_off_is_made_again(stream, start):
    app = start(Scanner())
    first = app.clip({"vod": "123456789", "start": 5, "end": 25, "name": "First"})
    app.rest(tick=.05)
    assert app.clip_state(first["id"])["state"] == "done" and "how" not in app.clip_state(first["id"])
    app.clips._turn.acquire()                               # the next never gets its turn
    second = app.clip({"vod": "123456789", "start": 30, "end": 45, "name": "Second"})
    app.remember(); app.stop()

    again = start(Scanner())
    assert again.clips.file(first["id"])[1] == "First.mp4"                  # still there to collect
    got = wait(lambda: again.clip_state(second["id"]))
    assert got["state"] == "done" and got["name"] == "Second.mp4"


def test_watching_a_clip_holds_it_off(start, monkeypatch):
    app = start(Scanner())
    monkeypatch.setattr(app_module, "WATCHING_S", .6)
    app.sent_at = time.time()
    began = time.time()
    app.rest(tick=.05)
    assert .5 < time.time() - began < 3


# --------------------------------------------- what the live pictures leave

def test_only_what_the_pictures_left_is_opened(world, tmp_path):
    world, path, lines = world
    look = looker(world, tmp_path)
    for n, line in enumerate(lines):
        look.index.add_channels([(f"streamer{n}", f"streamer{n}", ""), *((f"other{line.match_id}{i}", "x", "") for i in range(6))], live=True)
        look.index.sift(path.stem, line.match_id, 151, {f"streamer{n}": 42, **{f"other{line.match_id}{i}": 0 for i in range(6)}})
    said = []
    assert look.run([path], 0, lambda: None, said.append) == 4
    assert len(found(path)) == 4 and world.frames < 80
    assert not any("Finding out" in s for s in said)            # and nobody else was listed
    before = world.frames
    assert look.run([path], 0, lambda: None, said.append) == 0 and world.frames == before


def test_a_match_nobody_watched_is_searched_the_old_way(world, tmp_path):
    world, path, lines = world
    look = looker(world, tmp_path)
    for line in lines[:3]:
        look.index.sift(path.stem, line.match_id, 151, {})
    assert look.run([path], 0, lambda: None, lambda s: None) == 1
    assert {m for m, *_ in found(path)} == {"m3"}


def test_a_streamer_met_before_is_checked_first(world, tmp_path):
    """Found once by score alone; then one of that team is in another match."""
    world, path, lines = world
    look = looker(world, tmp_path)
    ask = look.channel("streamer0", [path], 0, lambda: None, lambda s: None)
    assert ask.startswith("Found")
    with db.session(path) as conn:
        team = conn.execute("SELECT their_team FROM encounter WHERE match_id = 'm0'").fetchone()[0]
        them = conn.execute("SELECT puuid FROM match_player WHERE match_id = 'm0' AND team = ? AND is_me = 0", (team,)).fetchone()[0]
        conn.execute("DELETE FROM match_player WHERE puuid = ? AND match_id <> 'm0'", (them,))
        conn.execute("UPDATE match_player SET puuid = ? WHERE rowid = (SELECT rowid FROM match_player WHERE match_id = 'm2' AND is_me = 0 LIMIT 1)", (them,))
        others = {r[0] for r in conn.execute("SELECT puuid FROM match_player WHERE match_id = 'm0' AND team = ? AND is_me = 0 AND puuid <> ?", (team, them))}
        conn.executemany("DELETE FROM match_player WHERE puuid = ? AND match_id <> 'm0'", [(p,) for p in others])
    world.add("later", "streamer0", lines[2].started - 3000, 12000, Mine(lines[2], 20).hud)
    look.index.mark_listed("streamer0")
    said, before = [], world.frames

    def go():
        if any("Finding out" in s for s in said):
            raise lookback.Stopped
    with pytest.raises(lookback.Stopped):
        look.run([path], 0, go, said.append)
    assert {(m, c) for m, c, _ in found(path)} == {("m0", "streamer0"), ("m2", "streamer0")}
    assert world.frames - before < 30


def test_an_update_stops_the_search_and_keeps_its_place(world, tmp_path):
    world, path, lines = world
    look = looker(world, tmp_path)
    look.enough = lambda: world.frames > 300
    with pytest.raises(lookback.Stopped):
        look.run([path], 0, lambda: None, lambda s: None)
    seen = sum(len(look.index.looked(path.stem, line.match_id)) for line in lines)
    assert seen > 100 and world.frames < 340                # only what was open was finished
    assert look.channel("streamer3", [path], 0, lambda: None, lambda s: None).startswith("Found")   # a check is seen through
    look.enough = lambda: False
    checked = world.frames
    look.run([path], 0, lambda: None, lambda s: None)
    assert len(found(path)) == 4 and world.frames - checked < 1300


def test_quiet_channels_are_asked_less_often(tmp_path):
    index, now = lookback.Index(tmp_path / "i.sqlite"), time.time()
    index.add_channels([(c, c, c) for c in ("quiet", "saved", "never")])
    index.add_channels([("live", "live", "live")], live=True)
    index.add_vods([lookback._vod("1", "saved", "", int(now - 86400), 3600)])
    for c in ("quiet", "saved", "live"):
        index.mark_listed(c)
    index._do("UPDATE channel SET listed = ? WHERE listed > 0", [(int(now - 2 * 86400),)])
    assert index.worth_listing(now - 3600)[0] == "live" and set(index.worth_listing(now - 3600)) == {"live", "saved", "never"}
    index._do("UPDATE channel SET listed = ? WHERE listed > 0", [(int(now - 8 * 86400),)])
    assert "quiet" in index.worth_listing(now - 3600)


def test_an_older_list_of_channels_still_opens(tmp_path):
    import sqlite3
    conn = sqlite3.connect(tmp_path / "i.sqlite")
    conn.executescript(lookback.SCHEMA); conn.execute("INSERT INTO channel (id, login, name) VALUES ('1','a','A')"); conn.commit(); conn.close()
    lookback.Index(tmp_path / "i.sqlite").add_channels([("1", "a", "A")], live=True)
    assert lookback.Index(tmp_path / "i.sqlite").worth_listing(time.time()) == ["1"]


def test_which_streams_pictures_rule_out():
    fit = lambda agree, against: povs.Fit(0, True, agree, against, agree)
    assert povs.ruled_out(fit(1, 3), 5) and povs.ruled_out(None, povs.BLIND)
    assert not povs.ruled_out(fit(3, 0), 5) and not povs.ruled_out(fit(1, 1), 5) and not povs.ruled_out(None, 1)


def test_live_pictures_are_gone_through_without_a_scan(tmp_path, played, monkeypatch):
    """Played while it was watching: the search for saved streams compares them itself."""
    path, lines = played
    monkeypatch.setattr(engine_, "missing_tools", lambda: [])
    settings = Settings(tmp_path / "home", MemoryStore())
    settings.secrets.set("henrik_key", "k"); settings.secrets.set("twitch_secret", "s")
    settings.update(mode="pc", twitch_id="t", every_hours=0, record="off", accounts=[{"riot_id": "Tester#0001", "region": "eu"}])
    e = engine_.Engine(settings)
    mine = web.config_for(e.cfg, "Tester#0001").db_path
    mine.write_bytes(path.read_bytes())
    called = []
    monkeypatch.setattr(povs, "waiting_for", lambda *a: [lines[0]])
    monkeypatch.setattr(e.strips, "count", lambda: 5)

    def find(db_path, store, tools, *, sifted, cancel, **kw):
        called.append(db_path)
        cancel.check()
        sifted(lines[0], 30, {"a": 12})
        e.resting = True
        with pytest.raises(lookback.Stopped):
            cancel.check()
        e.resting = False
        return 0
    monkeypatch.setattr(povs, "find", find)
    e._eyes = SimpleNamespace(twitch=None, readers=[], run=lambda *a: 0, matches=1, checked=0)
    try:
        e.look_back(False)
        assert called == [mine] and e.index.undecided(mine.stem, "m0") == {"a": 12}
    finally:
        e.stop()
