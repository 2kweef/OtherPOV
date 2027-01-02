"""Clips kept in the app: chat, tall versions, montages, and playing them."""

import json
import subprocess

import httpx
import pytest

from otherpov import app as app_module
from otherpov import chat, clips, library

from .test_app import PASSWORD, box, make  # noqa: F401
from .test_clips import needs_ffmpeg, stream, wait  # noqa: F401


def twitch(messages, page=5, broken=None):
    """Answers as Twitch does: a page of messages from an offset on."""
    asked = []

    def answer(request):
        asked.append(json.loads(request.content)["variables"])
        assert request.headers["client-id"]
        if broken:
            return httpx.Response(200, json=broken)
        at = asked[-1]["contentOffsetSeconds"]
        left = [m for m in messages if m[1] >= at]
        edges = [{"node": {"id": str(i), "contentOffsetSeconds": s, "commenter": who and {"displayName": who},
                           "message": {"userColor": "#FF7F50" if who else "red;}", "fragments": [
                               {"text": text}, {"text": "Kappa", "emote": {"emoteID": "25"}}, {"text": "x", "emote": {"emoteID": "../../a"}}]}}}
                 for i, s, who, text in left[:page]]
        return httpx.Response(200, json={"data": {"video": {"comments": {"edges": edges, "pageInfo": {"hasNextPage": len(left) > page}}}}})
    return chat.Chat(httpx.Client(transport=httpx.MockTransport(answer))), asked


TALK = [(i, s, None if i == 7 else f"viewer{i}", f"line {i}") for i, s in enumerate([1, 3, 12, 12, 12, 12, 12, 12, 12, 14, 30, 58, 61, 75, 130])]


def test_chat_comes_in_order_once_each():
    talk, asked = twitch(TALK)
    got = talk.between("123456789", 0, 62)
    assert [m["parts"][0]["text"] for m in got if m["at"] != 12] == ["line 0", "line 1", "line 9", "line 10", "line 11", "line 12"]
    assert len({m["parts"][0]["text"] for m in got}) == len(got)        # a second busier than a page doesn't repeat or stick
    assert got[0]["colour"] == "#FF7F50" and got[0]["parts"][1] == {"text": "Kappa", "emote": "25"} and "emote" not in got[0]["parts"][2]
    before = len(asked)
    assert len(talk.between("123456789", 10, 40)) and len(asked) == before      # already known
    for bad in (("../x", 0, 5), ("123456789", 0, 4000), ("123456789", 9, 9), ("123456789", float("nan"), 9)):
        with pytest.raises(ValueError):
            talk.between(*bad)


def test_chat_refused_is_said_plainly_and_not_hammered():
    talk, asked = twitch([], broken={"errors": [{"message": "failed integrity check"}]})
    for _ in range(3):
        with pytest.raises(chat.NoChat, match="isn't giving out"):
            talk.between("123456789", 0, 30)
    assert len(asked) == 1
    gone, _ = twitch([], broken={"data": {"video": None}})
    with pytest.raises(chat.NoChat, match="gone"):
        gone.between("123456789", 0, 30)


def film(path, size="1280x720", rate=60, seconds=4, sound=True):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d={seconds}",
                    *(["-f", "lavfi", "-i", f"sine=d={seconds}"] if sound else []), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    *(["-c:a", "aac"] if sound else []), str(path)], check=True)
    return path


@pytest.fixture
def shelf(tmp_path):
    lib = library.Library(tmp_path / "saved")
    for n, kw in enumerate(({}, {"size": "1920x1080", "rate": 30}, {"sound": False, "seconds": 3})):
        lib.folder.mkdir(exist_ok=True)
        lib.add(film(tmp_path / f"{n}.mp4", **kw), f"clip {n}.mp4", {"channel": "elani3", "map": "Haven", "started": 5})
    return lib


def picture(path, x, y):
    """The colour of one spot in the first picture."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"crop=2:2:{x}:{y}", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return tuple(raw[:3])


@needs_ffmpeg
def test_a_clip_kept_has_its_chat_and_survives_a_restart(stream, tmp_path):
    talk, _ = twitch(TALK)
    maker = clips.Clips(tmp_path / "clips", chat=talk)
    job = wait(lambda j=maker.ask("123456789", 10, 40, "Ace", True, {"channel": "elani3", "map": "Haven", "nonsense": 1}): maker.get(j["id"]))
    assert job["state"] == "done", job
    again = library.Library(tmp_path / "saved")
    clip = again.get(job["clip"])
    assert clip["name"] == "Ace.mp4" and clip["channel"] == "elani3" and clip["chat"] and 29 < clip["length"] < 33 and "nonsense" not in clip
    assert again.chat(job["clip"])[0]["at"] == 2 and again.path(job["clip"], "jpg").stat().st_size > 500
    assert not list((tmp_path / "clips").iterdir())
    refuse, _ = twitch([], broken={"errors": [{"message": "no"}]})
    maker = clips.Clips(tmp_path / "clips", chat=refuse)
    job = wait(lambda j=maker.ask("123456789", 10, 20, "Ace", True): maker.get(j["id"]))
    assert job["state"] == "done" and not maker.library.get(job["clip"])["chat"]        # still worth keeping without


@needs_ffmpeg
def test_vertical_puts_the_camera_on_top(shelf, tmp_path):
    source = tmp_path / "cam.mp4"       # red camera in the corner of a blue game
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:s=1280x720:r=30:d=2", "-f", "lavfi", "-i", "color=red:s=320x180:r=30:d=2",
                    "-filter_complex", "overlay=40:60", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)], check=True)
    clip_id = shelf.add(source, "cam.mp4", {"channel": "Elani3"})
    maker = clips.Clips(tmp_path / "clips", shelf, twitch([])[0])
    job = wait(lambda j=maker.vertical(clip_id, [40 / 1280, 60 / 720, .25, .25]): maker.get(j["id"]))
    assert job["state"] == "done", job
    made = shelf.get(job["clip"])
    assert (made["width"], made["height"], made["kind"], made["name"]) == (1080, 1920, "vertical", "cam vertical.mp4")
    red, blue = picture(shelf.path(job["clip"]), 540, 200), picture(shelf.path(job["clip"]), 540, 1200)
    assert red[0] > 200 > 60 > red[2] and blue[2] > 200 > 60 > blue[0]
    assert library.Library(shelf.folder).faces() == {"elani3": [0.0312, 0.0833, 0.25, 0.25]}
    with pytest.raises(ValueError, match="already"):
        maker.vertical(job["clip"], None)
    job = wait(lambda j=maker.vertical(clip_id, None, False): maker.get(j["id"]))
    assert job["state"] == "done" and maker.file(job["id"])[1] == "cam vertical.mp4" and shelf.faces() == {"elani3": None}
    for bad in ([0, 0, 0, 0], [2, 0, .5, .5], "abcd", [0, 0, float("nan"), 1], [1, 2]):
        with pytest.raises(ValueError):
            maker.vertical(clip_id, bad)


@needs_ffmpeg
@pytest.mark.parametrize("other", [False, True])
def test_a_montage_of_clips_that_dont_match(shelf, tmp_path, monkeypatch, other):
    if other:       # any second encoder will do to show it isn't tied to one
        monkeypatch.setattr(clips, "encoder", lambda: ("-c:v", "mpeg4", "-q:v", "5"))
    maker = clips.Clips(tmp_path / "clips", shelf, twitch([])[0])
    ids = [c["id"] for c in sorted(shelf.public()["clips"], key=lambda c: c["name"])]
    job = wait(lambda j=maker.montage([ids[2], ids[0], ids[1]], "Best: of"): maker.get(j["id"]))
    assert job["state"] == "done", job
    made = shelf.get(job["clip"])
    assert 10.7 < made["length"] < 11.5 and (made["width"], made["height"], round(made["fps"]), made["sound"]) == (1920, 1080, 60, True)
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(shelf.path(job["clip"])), "-f", "null", "-"], check=True)
    short = tmp_path / "short.mp4"       # whose sound stops before its picture
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=5", "-f", "lavfi", "-i", "sine=d=1",
                    "-c:v", "libx264", "-c:a", "aac", "-pix_fmt", "yuv420p", str(short)], check=True)
    sid = shelf.add(short, "short.mp4", {})
    job = wait(lambda j=maker.montage([sid, ids[0]], "x", False): maker.get(j["id"]))
    assert 8.8 < library.look(maker.file(job["id"])[0])["length"] < 9.4
    for bad in ([ids[0]], ids * 7, "x", None):
        with pytest.raises(ValueError):
            maker.montage(bad, "x")
    with pytest.raises(library.Gone):
        maker.montage([ids[0], "0" * 32], "x")


@needs_ffmpeg
def test_no_room_is_said_before_the_work(shelf, tmp_path):
    shelf.room = 10
    maker = clips.Clips(tmp_path / "clips", shelf, twitch([])[0])
    with pytest.raises(ValueError, match="Delete some"):
        maker.ask("123456789", 0, 10, "x", True)


@needs_ffmpeg
def test_saved_clips_from_the_app_and_a_browser(make, box, tmp_path, monkeypatch):
    url, there = box()
    monkeypatch.setattr(app_module, "downloads", lambda: tmp_path / "Downloads")
    there.library.folder.mkdir(parents=True, exist_ok=True)
    clip_id = there.library.add(film(tmp_path / "a.mp4"), "Haven Ace.mp4", {"channel": "elani3"}, [{"at": 1, "name": "x", "colour": "", "parts": []}])
    talk, _ = twitch(TALK, page=20)
    there.chat = talk
    here, c = make(mode="server", server_url=url, server_password=PASSWORD)
    raw = there.library.path(clip_id).read_bytes()
    with httpx.Client(base_url=url) as web:
        assert web.get(f"/app/saved/{clip_id}.mp4").status_code == 401 and web.get("/app/saved").status_code == 401
        web.post("/login", json={"password": PASSWORD}, headers={"X-OtherPOV": "login"})
        for way in (web, c):                        # straight from the server, and through the PC
            path = f"/app/saved/{clip_id}.mp4"
            assert way.get(path).content == raw
            part = way.get(path, headers={"Range": "bytes=100-199"})
            assert part.status_code == 206 and part.content == raw[100:200] and part.headers["content-range"] == f"bytes 100-199/{len(raw)}"
            assert way.get(path, headers={"Range": "bytes=-50"}).content == raw[-50:]
            assert way.get(path, headers={"Range": "bytes=0-"}).status_code == 206
            assert way.get(path, headers={"Range": f"bytes={len(raw)}-"}).status_code == 416
            assert way.get(f"/app/saved/{clip_id}.jpg").content[:2] == b"\xff\xd8"
            assert way.get(f"/app/saved/{'0' * 32}.mp4").status_code == 410
        assert "attachment" in web.get(f"/app/saved/{clip_id}.mp4?download=1").headers["content-disposition"]
        assert web.get("/app/local").status_code != 200
    assert [x["name"] for x in c.get("app/saved").json()["clips"]] == ["Haven Ace.mp4"]
    assert c.get("app/saved/chat", params={"id": clip_id}).json()["messages"][0]["at"] == 1
    assert len(c.get("app/chat", params={"vod": "123456789", "from": 0, "to": 60}).json()["messages"]) == 12
    assert c.get("app/chat", params={"vod": "123456789", "from": "x", "to": 60}).status_code == 400
    assert c.post("app/clip/save", json={"id": clip_id, "saved": True}).json()["name"] == "Haven Ace.mp4"
    mine = c.get("app/local").json()["clips"]
    assert [x["name"] for x in mine] == ["Haven Ace.mp4"] and c.get(f"app/local/{mine[0]['id']}.mp4").content == raw
    assert c.get(f"app/local/{'0' * 32}.mp4").status_code == 410
    assert c.post("app/saved/rename", json={"id": clip_id, "name": "../Best/ace?.mp4"}).json()["clips"][0]["name"] == "Bestace.mp4"
    job = c.post("app/saved/vertical", json={"id": clip_id, "box": None, "keep": True}).json()
    assert wait(lambda: c.get("app/clip", params={"id": job["id"]}).json())["state"] == "done"
    assert len(c.get("app/saved").json()["clips"]) == 2
    left = c.post("app/saved/delete", json={"id": clip_id}).json()["clips"]
    assert len(left) == 1 and not list(there.library.folder.glob(f"{clip_id}.*"))
    assert c.post("app/saved/delete", json={"id": clip_id}).status_code >= 400
    assert c.post("app/saved/delete", json={"id": "../../keys"}).status_code >= 400
