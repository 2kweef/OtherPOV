"""Finding streamers in old matches, against a Twitch made up for the purpose."""

import random
import shutil
import subprocess
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from clipsvalorant import db, web
from clipsvalorant.twitch import Vod
from clipsvalorant.vod import parse_index
from otherpov import lookback, povs

from .test_povs import Game, Mine, played  # noqa: F401


class World:
    """Broadcasts by id, each a function from the time of day to a scoreboard."""

    def __init__(self):
        self.shows, self.vods, self.frames, self.down = {}, {}, 0, False

    def add(self, vod_id, channel, created, length, hud):
        self.shows[vod_id] = hud
        self.vods[vod_id] = lookback._vod(vod_id, channel, "ranked", int(created), int(length))

    # as Eyes
    def fresh(self):
        pass

    def prepare(self, wanted):
        if self.down:
            raise lookback.Unavailable("down")

    def glance(self, vod_id, at):
        at = at - at % 10
        return at, self.frame(vod_id, at)

    def frame(self, vod_id, at):
        self.frames += 1
        return self.shows[vod_id](self.vods[vod_id].created_epoch + at)

    # as Twitch
    def game_id(self):
        return "516575"

    def _paginate(self, path, params, *, limit):
        if params["language"] == "fr" and params["period"] == "week" and params["sort"] == "views":
            for v in self.vods.values():
                yield {"id": v.id, "user_id": v.channel_id, "user_login": v.channel_id, "user_name": v.channel_id.title(),
                       "title": "", "created_at": v.created_at, "duration": f"{v.duration_s}s"}

    def videos(self, channel, *, limit=100):
        return [v for v in self.vods.values() if v.channel_id == channel]

    def users(self, *, logins):
        have = {v.channel_id for v in self.vods.values()}
        return [{"id": n, "login": n, "display_name": n.title()} for n in logins if n in have]


def looker(world, tmp_path):
    out = lookback.Lookback(lookback.Index(tmp_path / "look.sqlite"), lambda: world, world, [None, None], "eu", nap=lambda s: None)
    out._read = lambda reader, hud, channel: hud
    return out


def crowd(rng, line, world, n):
    for i in range(n):
        games = [Game(rng, line.zero - rng.uniform(0, 2400))]
        while games[-1].end < line.zero + line.length:
            games.append(Game(rng, games[-1].end + rng.uniform(120, 600)))
        world.add(f"x{line.match_id}{i}", f"other{line.match_id}{i}", line.zero - 5000, 14000,
                  lambda w, games=games: next((h for g in games if g.start <= w < g.end and (h := g.hud(w))), None))


@pytest.fixture
def world(played, monkeypatch):
    monkeypatch.setattr(lookback, "SETTLE_S", 0); monkeypatch.setattr(lookback, "NAMED_SETTLE_S", 0)     # one of these only just ended
    path, lines = played
    rng, world = random.Random(11), World()
    for n, line in enumerate(lines):
        crowd(rng, line, world, 150)
        real = Mine(line, rng.choice((3, 15, 200)), n % 2 == 0, rng.uniform(95, 122))
        world.add(f"real{n}", f"streamer{n}", line.started - 3000, 12000, real.hud)
    with db.session(path) as conn:
        conn.execute("DELETE FROM encounter")
    return world, path, lines


def found(path):
    with db.session(path) as conn:
        return {(r["match_id"], r["channel_id"], r["same_team"]) for r in conn.execute(
            "SELECT * FROM encounter WHERE verdict = 'confirmed'")}


def test_the_streamer_is_found_among_hundreds(world, tmp_path):
    world, path, lines = world
    look, said = looker(world, tmp_path), []
    assert look.run([path], 0, lambda: None, said.append) == 4
    assert found(path) == {(line.match_id, f"streamer{n}", int(n % 2 == 0)) for n, line in enumerate(lines)}
    assert world.frames < 604 * 2.5             # most are dismissed after a frame or two
    assert any("saved streams, match 2 of 4" in s for s in said)
    before = world.frames
    assert look.run([path], 0, lambda: None, said.append) == 0 and world.frames == before    # never twice


def test_stopping_keeps_what_was_done(world, tmp_path):
    world, path, lines = world
    look, left = looker(world, tmp_path), [900]

    def go():
        left[0] -= 1
        if left[0] < 0:
            raise lookback.Stopped
    with pytest.raises(lookback.Stopped):
        look.run([path], 0, go, lambda s: None)
    look.run([path], 0, lambda: None, lambda s: None)
    assert len(found(path)) == 4


def test_twitch_being_down_writes_nothing_off(world, tmp_path):
    world, path, lines = world
    look = looker(world, tmp_path)
    world.down = True
    with pytest.raises(lookback.Unavailable):
        look.run([path], 0, lambda: None, lambda s: None)
    assert not any(look.index.looked(path.stem, line.match_id) for line in lines)


def test_asking_about_one_streamer(world, tmp_path):
    world, path, lines = world
    look = looker(world, tmp_path)
    ask = lambda name: look.channel(name, [path], 0, lambda: None, lambda s: None)
    assert ask("https://www.twitch.tv/Streamer2") == "Found Streamer2 in 1 match."
    assert ask("streamer2") == "Streamer2 is already in your list. Nothing new."
    assert "but wasn't in it" in ask("otherm15")
    assert ask("nobody") == "Twitch has no channel called nobody."
    with pytest.raises(ValueError):
        ask("not a name!")
    assert found(path) == {("m2", "streamer2", 1)}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_glance_reads_the_start_of_one_piece(tmp_path, monkeypatch):
    from PIL import Image

    site = tmp_path / "site"
    site.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=red:s=852x480:r=30:d=10,format=yuv420p[a];color=blue:s=852x480:r=30:d=10,format=yuv420p[b];[a][b]concat=n=2,noise=alls=40:allf=t",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-hls_time", "10", "-hls_list_size", "0",
                    str(site / "index.m3u8")], check=True)
    sent = []

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
        def copyfile(self, source, out):
            total = 0
            try:
                while piece := source.read(16384):
                    out.write(piece); total += len(piece)
            except OSError:
                pass
            sent.append(total)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/index.m3u8"
    eyes = lookback.Eyes(tmp_path / "frames")
    eyes._indexes["1"] = parse_index((site / "index.m3u8").read_text(), base)
    at, path = eyes.glance("1", 17)
    assert at == pytest.approx(10, abs=.1)
    r, g, b = Image.open(path).convert("RGB").resize((1, 1)).getpixel((0, 0))
    assert b > 150 > r
    assert eyes.glance("1", 99)[1] is None
    server.shutdown()
    print("sent", sent, "of", [p.stat().st_size for p in site.glob("*.ts")])


def test_one_ytdlp_opens_a_batch(tmp_path, monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append(args)
        out = "" if len(calls) == 2 else "v11\thttps://a/x.m3u8\nv12\thttps://a/y.m3u8\n"
        return subprocess.CompletedProcess(args, 1, out, "")
    monkeypatch.setattr(lookback.subprocess, "run", run)
    eyes = lookback.Eyes(tmp_path / "f")
    eyes.prepare(["11", "12", "13"])
    assert eyes.playlist("11") == "https://a/x.m3u8" and eyes.playlist("13") is None
    eyes.prepare(["11", "12", "13"])
    assert len(calls) == 1
    with pytest.raises(lookback.Unavailable):
        eyes.prepare([str(n) for n in range(20, 30)])
    assert "20" not in eyes._playlists


def test_no_stream_delay_is_a_blind_spot(played, tmp_path):
    line, rng = played[1][1], random.Random(2)
    look = looker(World(), tmp_path)
    for delay in range(0, 300, 5):
        look.eyes = world = World()
        world.add("r", "s", line.started - 3000, 12000, Mine(line, delay, delay % 2 == 0, rng.uniform(95, 122)).hud)
        assert look.examine(None, line, world.vods["r"], lambda: None), delay


def test_asking_from_the_page(tmp_path):
    from otherpov.engine import Engine
    from otherpov.settings import MemoryStore, Settings

    settings = Settings(tmp_path / "home", MemoryStore())
    settings.secrets.set("henrik_key", "k")
    settings.update(mode="pc", accounts=[{"riot_id": "Tester#0001", "region": "eu"}], every_hours=0, record="off")
    engine = Engine(settings)
    try:
        with pytest.raises(RuntimeError, match="Twitch keys"):
            engine.ask("somebody")
        assert engine.look_back(False) == 60 and engine.looking == ""
        assert engine._looker()._workers() == 4
        settings.apply({"one_at_a_time": True})
        assert engine._looker()._workers() == 1
    finally:
        engine.stop()


def test_somebody_named_like_a_player_comes_first(world, tmp_path):
    """Newline23 streams as Newline23TV under a title that never says Valorant."""
    world, path, lines = world
    line = lines[1]
    with db.session(path) as conn:
        them = conn.execute("SELECT * FROM match_player WHERE match_id = 'm1' AND team = 'Red' LIMIT 1").fetchone()
        conn.execute("UPDATE match_player SET name = 'Newline23' WHERE id = ?" if "id" in them.keys() else
                     "UPDATE match_player SET name = 'Newline23' WHERE match_id = 'm1' AND puuid = ?", (them["id"] if "id" in them.keys() else them["puuid"],))
        conn.execute("INSERT INTO encounter (match_id, puuid, riot_id, channel_id, channel_login, vod_id, verdict, evidence, found_at)"
                     " VALUES ('m1', ?, 'Newline23#0001', 'newline23tv', 'newline23tv', 'n1', 'rejected', '{}', 'x')", (them["puuid"],))
    world.add("n1", "newline23tv", line.started - 3000, 12000, Mine(line, 15, False, 110).hud)
    look, said = looker(world, tmp_path), []

    def go():
        if any("Finding out" in s for s in said):
            raise lookback.Stopped                  # found without the long search
    with pytest.raises(lookback.Stopped):
        look.run([path], 0, go, said.append)
    with db.session(path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM encounter WHERE channel_id = 'newline23tv'")]
    assert [(r["verdict"], r["riot_id"], r["puuid"]) for r in rows] == [("confirmed", "Newline23#0001", them["puuid"])]
    assert world.frames < 60

    # A later scan by name that can't read the lobby must not undo it.
    from clipsvalorant import resolve
    from clipsvalorant.models import Player
    with db.session(path) as conn:
        cand = resolve.Candidate("m1", Player(puuid=them["puuid"], name="Newline23", tag="0001", team="Red"),
                                 "newline23tv", "newline23tv", "", "name_prefix")
        cand.evidence.vod_overlap_s, cand.evidence.vod_covers, cand.evidence.vod_not_this_match = 2000, True, True
        assert cand.verdict == "rejected"
        resolve._remember_encounter(conn, "m1", cand, False)
        resolve.restate_verdicts(conn)
        assert conn.execute("SELECT verdict FROM encounter WHERE channel_id = 'newline23tv'").fetchone()[0] == "confirmed"


def test_names():
    assert "newline23tv" in lookback.guesses("Newline23") and "a_b_c" in lookback.guesses("a b c")
    assert povs.alike("Newline23", "Newline23TV") and povs.alike("JuliONline", "JuliONline_")
    assert not povs.alike("Al", "Alinity") and not povs.alike("", "x") and not povs.alike("d3d", "d3dx")


def test_a_bad_connection_and_a_bad_name_dont_end_the_search(world, tmp_path):
    import httpx
    from clipsvalorant.twitch import TwitchError

    world, path, lines = world
    rng, users, videos, pages = random.Random(4), world.users, world.videos, world._paginate

    def shaky(call):
        def go(*a, **k):
            if rng.random() < .1:
                raise httpx.ReadTimeout("slow")
            return call(*a, **k)
        return go

    def strict(*, logins):
        if "tallgrasstv" in logins:
            raise TwitchError("400 on /users: Invalid login names")
        return users(logins=logins)
    world.users, world.videos = shaky(strict), shaky(videos)
    world._paginate = shaky(lambda *a, **k: list(pages(*a, **k)))
    look = looker(world, tmp_path)
    assert look.run([path], 0, lambda: None, lambda s: None) == 4 and look.checked > 500


def test_one_odd_broadcast_is_passed_over(world, tmp_path):
    world, path, lines = world
    world.shows["xm15"] = lambda w: 1 / 0
    look = looker(world, tmp_path)
    assert look.run([path], 0, lambda: None, lambda s: None) == 4 and look.failed == 1


def test_no_impossible_names():
    assert not any(x.startswith("_") for n in ("_abc", "a b", "Newline23", "__") for x in lookback.guesses(n))


def test_stopping_the_search_for_one_account(tmp_path, monkeypatch):
    from otherpov import engine as engine_
    from otherpov.settings import MemoryStore, Settings

    monkeypatch.setattr(engine_, "missing_tools", lambda: [])
    settings = Settings(tmp_path / "home", MemoryStore())
    settings.secrets.set("henrik_key", "k"); settings.secrets.set("twitch_secret", "s")
    settings.update(mode="pc", twitch_id="t", every_hours=0, record="off",
                    accounts=[{"riot_id": n, "region": "eu"} for n in ("One#1", "Two#2", "Three#3")])
    e = engine_.Engine(settings)
    searched = []

    class Fake:
        matches, checked = 3, 10

        def run(self, paths, since, go, say):
            who = paths[0].stem
            searched.append(who)
            say("busy")
            if len(searched) == 2:
                assert e.looking_for == "One#1"
                settings.apply({"not_searched": ["One#1"]})     # pressed Stop halfway
            go()
    e._eyes = Fake()
    try:
        settings.apply({"search_first": "Two#2"})
        assert e.plan() == ["Two#2", "One#1", "Three#3"]
        assert e.look_back(False) == 2                          # starts again without One
        assert e.look_back(False) == engine_.LOOK_AGAIN_S
        assert searched == ["ui-two-2", "ui-one-1", "ui-two-2", "ui-three-3"]
        assert set(e.looked) == {"two#2", "three#3"} and e.looked["two#2"]["checked"] == 20
        settings.apply({"not_searched": []})
        assert "One#1" in e.plan()
    finally:
        e.stop()


def test_a_stream_the_user_vouched_for_gets_its_timing(world, tmp_path):
    from otherpov import povs
    world, path, lines = world
    look = looker(world, tmp_path)
    ask = lambda name: look.channel(name, [path], 0, lambda: None, lambda s: None)
    assert ask("streamer2").startswith("Found")
    with db.session(path) as c:         # as the name search would have left it
        c.execute("DELETE FROM match_vod_offset")
        c.execute("UPDATE encounter SET puuid = 'named', riot_id = 'Some#one', verdict = 'likely', evidence = '{}'")
    assert povs.say_so(path, "m2", "streamer2", True)
    assert ask("streamer2").startswith("Found")
    with db.session(path) as c:
        rows = c.execute("SELECT puuid, verdict FROM encounter").fetchall()
        assert [tuple(r) for r in rows] == [("named", "confirmed")]     # once, not twice
        assert c.execute("SELECT method FROM match_vod_offset").fetchone()[0] == "measured"
    assert "already" in ask("streamer2")
    with db.session(path) as c:
        c.execute("DELETE FROM match_vod_offset")
        c.execute("UPDATE encounter SET verdict = 'likely', evidence = '{}'")
    povs.say_so(path, "m2", "streamer2", True)
    look.match = lambda *a, **k: 0
    assert "stay estimated" in ask("streamer2")


def opener(monkeypatch, tmp_path, hangs, still=()):
    """yt-dlp, answering in order until it meets a broadcast that hangs."""
    calls = []

    def run(args, **kw):
        ids = [a.rsplit("/", 1)[1] for a in args if "/videos/" in a]
        calls.append(ids)
        out = ""
        for v in ids:
            if v in hangs and "--force-ipv4" not in args or v in still:
                raise subprocess.TimeoutExpired(args, 1, output=(out + "v99\thttps://cut").encode())
            out += f"v{v}\thttps://a/{v}.m3u8\n"
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(lookback.subprocess, "run", run)
    return lookback.Eyes(tmp_path / "f"), calls


def test_a_slow_broadcast_costs_only_itself(tmp_path, monkeypatch):
    ids = [str(n) for n in range(10, 26)]
    eyes, calls = opener(monkeypatch, tmp_path, {"13"})
    assert eyes.prepare(ids) == set()               # slow once, fine on the second go
    assert all(eyes._playlists[v] for v in ids) and "99" not in eyes._playlists
    assert calls[1] == ["13", "14", "15", "16"]

    eyes, calls = opener(monkeypatch, tmp_path, {"13"}, {"13"})
    late = eyes.prepare(ids)
    assert "13" in late and not late & set(eyes._playlists)
    assert {"10", "11", "12"} <= set(eyes._playlists)

    eyes, calls = opener(monkeypatch, tmp_path, set(ids), set(ids))
    with pytest.raises(lookback.Unavailable, match="too long"):
        eyes.prepare(ids)
    assert len(calls) == 2 and not eyes._playlists
    assert eyes.prepare([]) == set()


def test_what_was_too_slow_is_tried_again(world, tmp_path):
    world, path, lines = world
    look = looker(world, tmp_path)
    slow = {v.id for v in world.vods.values() if v.channel_id == "streamer2"}
    world.prepare = lambda wanted: slow & set(wanted)
    ask = lambda: look.channel("streamer2", [path], 0, lambda: None, lambda s: None)
    assert "too slow" in ask()
    first = look.run([path], 0, lambda: None, lambda s: None)
    assert look.failed and not any(c == "streamer2" for _, c, _ in found(path))
    world.prepare = lambda wanted: None
    assert look.run([path], 0, lambda: None, lambda s: None) >= 1
    assert any(c == "streamer2" for _, c, _ in found(path))
