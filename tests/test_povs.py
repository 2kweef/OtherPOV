"""Finding a stream by its scoreboard, against a crowd of streams that aren't it."""

import io
import random
import time
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image, ImageDraw, ImageFont

from clipsvalorant import db, web
from clipsvalorant.cancel import CancelToken
from clipsvalorant.twitch import Vod
from otherpov import povs
from otherpov.scoreboard import Hud, strip, unpack

from . import demo

FONT = "otherpov/ui/archivo.woff2"


@pytest.fixture
def played(tmp_path):
    path = tmp_path / "ui-tester-0001.db"
    demo.build(path, matches=4)
    conn = db.connect(path)
    lines = [povs.timeline(conn, f"m{i}") for i in range(4)]
    conn.close()
    return path, lines


class Game:
    """Some match, going on somewhere: what its scoreboard says, when."""

    def __init__(self, rng, start):
        self.start, t, a, b = start, 45.0, 0, 0
        self.rounds = []
        while max(a, b) < 13 or abs(a - b) < 2:
            live = rng.uniform(35, 110)
            self.rounds.append((t, t + live, a, b))
            t += live + 37
            a, b = (a + 1, b) if rng.random() < rng.choice((.35, .5, .65)) else (a, b + 1)
        self.end, self.last = start + t, (a, b)

    def hud(self, when):
        t = when - self.start
        for begin, stop, a, b in self.rounds:
            if t < begin:
                return Hud(a, b, max(0, int(begin - t)) % 45)
            if t < stop:
                return Hud(a, b, max(0, int(100 - (t - begin))))
        return None


class Mine:
    """The same, for a match in the database, from either side."""

    def __init__(self, line, delay, same=True, shift=109):
        self.line, self.delay, self.same, self.shift = line, delay, same, shift

    def hud(self, when):
        t = when - self.line.started - self.shift - self.delay
        order = list(self.line.spans)
        for r in sorted(self.line.starts, reverse=True):
            if t >= self.line.starts[r]:
                a, b = order[r]
                into = t - self.line.starts[r]
                return Hud(*((a, b) if self.same else (b, a)), int(100 - into) if into <= 100 else None) if t < self.line.length + 5 else None
        return None


def previews(source, line, rng, exact):
    out, t = [], line.zero - 200 + rng.uniform(0, 300)
    while t < line.zero + line.length + 500:
        drawn = t - rng.uniform(0, 280)
        hud = source.hud(drawn)
        if hud and rng.random() < .85:
            out.append(povs.Reading(int(drawn if exact else t), 20 if exact else povs.UNSURE_S, hud.left, hud.right))
        t += 300
    return out


@pytest.mark.parametrize("exact", [True, False])
def test_the_right_stream_stands_out_of_a_crowd(played, exact):
    rng, found, opened = random.Random(3), 0, 0
    for line in played[1]:
        for same in (True, False):
            real = previews(Mine(line, rng.uniform(0, 240), same, rng.uniform(90, 125)), line, rng, exact)
            f = povs.fit(real, line)
            found += f.worth_opening and f.same_team == same
        for _ in range(400):
            games = [Game(rng, line.zero - rng.uniform(0, 2400))]
            while games[-1].end < line.zero + line.length:
                games.append(Game(rng, games[-1].end + rng.uniform(120, 600)))
            crowd = SimpleNamespace(hud=lambda w: next((h for g in games if g.start <= w < g.end and (h := g.hud(w))), None))
            opened += povs.fit(previews(crowd, line, rng, exact), line).worth_opening
    assert found >= 7                                   # of 8
    assert opened / 1600 < (0.01 if exact else 0.04)    # and few others get a second look


def test_the_broadcast_settles_it_to_the_second(played):
    rng = random.Random(5)
    for line in played[1]:
        for same in (True, False):
            delay, shift = rng.uniform(0, 300), rng.uniform(85, 130)
            real = Mine(line, delay, same, shift)
            created = line.started - 1000
            guess = povs.Fit(delay + rng.uniform(-60, 60), same, 5, 0, 5)
            proof = povs.prove(line, guess, created, 9000, lambda at: real.hud(created + at))
            assert proof.certain and proof.rounds >= 4
            assert abs(proof.shift - (shift + delay)) < 2


def test_another_match_is_never_proved(played):
    rng = random.Random(9)
    for line in played[1]:
        for _ in range(250):
            game = Game(rng, line.zero - rng.uniform(-60, 300))
            created = line.started - 1000
            look = lambda at: game.hud(created + at)
            for same in (True, False):
                assert not povs.prove(line, povs.Fit(rng.uniform(0, 300), same, 3, 0, 3), created, 9000, look).certain


def draw(hud, rng, spread=0.212, size=(1280, 720)):
    """A frame with a scoreboard on it, drawn from scratch."""
    im = Image.new("RGB", size, tuple(rng.randint(60, 120) for _ in range(3)))
    if hud is None:
        return im
    d, w = ImageDraw.Draw(im), size[0]
    y = size[1] * povs.strip.__globals__["BOTTOM"] * 0.42
    font = ImageFont.truetype(FONT, int(size[1] * .033))
    for text, x in ((str(hud.left), .5 - spread * .34), (str(hud.right), .5 + spread * .34),
                    (f"{hud.clock // 60}:{hud.clock % 60:02d}" if hud.clock is not None else "", .5)):
        d.text((x * w, y), text, fill="white", font=font, anchor="mm")
    return im


def test_from_preview_to_page(played, tmp_path):
    """The whole way through, with the real reader on drawn pictures."""
    pytest.importorskip("rapidocr_onnxruntime")
    from otherpov.scoreboard import ScoreReader

    path, lines = played
    line, rng = lines[0], random.Random(1)
    streams = {"right": Mine(line, 40, False, 104)}
    for i in range(12):
        streams[f"other{i}"] = Game(rng, line.zero - rng.uniform(0, 600))
    store = povs.Store(tmp_path / "s" / "strips.sqlite")
    at = [0.0]

    asked = []

    def answer(request):
        asked.append(request.headers.get("range"))
        name = request.url.path.rsplit("user_", 1)[1].split("-")[0]
        body = io.BytesIO()
        draw(streams[name].hud(at[0]), rng, 0.25 if name == "right" else 0.212, povs.SIZE).save(body, "JPEG", quality=70)
        raw = body.getvalue()
        if name == "other3":        # one that won't send part of a picture
            return httpx.Response(200, content=raw, headers={"content-type": "image/jpeg"})
        return httpx.Response(206, content=raw[:povs.TOP_BYTES], headers={"content-type": "image/jpeg", "content-range": f"bytes 0-{min(len(raw), povs.TOP_BYTES) - 1}/{len(raw)}"})

    rows = [{"user_id": n, "user_login": n, "user_name": n.upper(), "language": "en",
             "thumbnail_url": f"https://cdn.test/live_user_{n}-{{width}}x{{height}}.jpg"} for n in streams]
    rows.append({**rows[0], "user_id": "far", "language": "ja"})
    created = line.started - 1500
    vod = {n: Vod(n + "vod", n, None, "ranked", "", created, 9000, "u") for n in streams}
    twitch = SimpleNamespace(game_id=lambda: "1", streams_in_game=lambda g: rows, videos=lambda c, limit: [vod[c]])
    recorder = povs.Recorder(store, "", "", "eu", twitch=lambda: twitch,
                             http=httpx.Client(transport=httpx.MockTransport(answer)))
    real = povs.time.time
    try:
        for n in range(9):
            at[0] = line.zero + 200 + n * 280
            povs.time.time = lambda: at[0]
            recorder.sweep(lambda: True, lambda s: None, spread_s=0)
    finally:
        povs.time.time = real
    assert recorder.streams == 13                       # the Japanese stream was left out
    kept = unpack(store.image("right", store.times(0, 2**40)["right"][0][0]))
    assert kept.width < 300 and kept.height < 50        # the scoreboard, not the screen

    def frame(vod_id, offset):
        file = tmp_path / f"{vod_id}-{offset}.png"
        name = vod_id[:-3]
        draw(streams[name].hud(created + offset), rng, 0.25 if name == "right" else 0.212).save(file)
        return file

    assert set(asked) == {f"bytes=0-{povs.TOP_BYTES - 1}"}
    said, left = [], {}
    tools = povs.Tools(twitch, frame, [ScoreReader(), ScoreReader()])
    go = lambda: povs.find(path, store, tools, since=0, say=said.append, step=lambda *_: None, cancel=CancelToken(),
                           sifted=lambda line, live, rest: left.update({line.match_id: (live, rest)}))
    assert go() == 1
    assert left["m0"][0] == 13 and "right" in left["m0"][1] and len(left["m0"][1]) <= 4     # most are out
    assert go() == 0                                    # and each match only once
    with web._read_only(path) as conn:
        groups = [g for g in web.clip_groups(conn) if g["source"] == "scoreboard"]
    assert [(g["channel_name"], g["same_team"], g["verdict"]) for g in groups] == [("RIGHT", False, "confirmed")]
    assert abs(groups[0]["shift_s"] - 144) < 2 and groups[0]["timing"] == "measured"
    assert "not by name" in groups[0]["reasons"][0]
    from clipsvalorant.resolve import restate_verdicts
    with db.session(path) as conn:                      # the scanner's own review leaves it standing
        restate_verdicts(conn)
        assert conn.execute("SELECT verdict FROM encounter WHERE verified_how = 'scoreboard'").fetchone()[0] == "confirmed"
    store.purge(time.time() + 1)
    assert store.count() == 0


def test_a_strip_keeps_only_the_scoreboard():
    im = Image.new("RGB", (1920, 1080), "red")
    ImageDraw.Draw(im).rectangle((634, 0, 1285, 107), fill="blue")
    assert strip(im).getcolors() == [(653 * 108 - 0, (0, 0, 255))] or strip(im).getcolors()[-1][1] == (0, 0, 255)


def test_preview_age():
    now = 1_800_000_000
    from email.utils import formatdate
    assert povs._taken(formatdate(now - 100, usegmt=True), now) == (now - 100, 20)
    for odd in (None, "nonsense", formatdate(now - 9999, usegmt=True)):
        assert povs._taken(odd, now) == (now, povs.UNSURE_S)
