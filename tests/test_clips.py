"""Cutting clips, from a broadcast served on this machine."""

import json
import shutil
import subprocess
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from clipsvalorant.vod import parse_index
from otherpov import app as app_module
from otherpov import clips

from .test_app import PASSWORD, box, make, remote  # noqa: F401

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


@pytest.fixture(params=["mpegts", "fmp4"])
def stream(tmp_path, monkeypatch, request):
    """90 seconds with sound, in ten second pieces, one of them silenced."""
    site = tmp_path / "site"
    site.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=90", "-f", "lavfi", "-i", "sine=d=90",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "60", "-c:a", "aac",
                    "-hls_time", "10", "-hls_list_size", "0", "-hls_segment_type", request.param, str(site / "index.m3u8")], check=True)
    text = (site / "index.m3u8").read_text()
    ext = "ts" if request.param == "mpegts" else "m4s"
    (site / f"index3.{ext}").rename(site / f"index3-muted.{ext}")
    (site / "index.m3u8").write_text(text.replace(f"index3.{ext}", f"index3-unmuted.{ext}"))
    asked = []

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a): asked.append(self.path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/index.m3u8"
    monkeypatch.setattr(clips._Source, "_resolve", lambda self, vod: base if vod == "123456789" else None)
    yield asked
    server.shutdown()


def wait(get):
    for _ in range(1800):
        job = get()
        if job["state"] not in ("waiting", "running"):
            return job
        time.sleep(.05)
    raise AssertionError(job)


def length(path):
    got = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", str(path)],
                                    capture_output=True, text=True).stdout)
    return float(got["format"]["duration"]), {s["codec_type"] for s in got["streams"]}


@needs_ffmpeg
def test_a_clip_is_the_part_asked_for(stream, tmp_path):
    maker = clips.Clips(tmp_path / "clips")
    job = wait(lambda j=maker.ask("123456789", 25, 57, "Bind Ace: 1v3/clutch"): maker.get(j["id"]))
    assert job["state"] == "done", job
    path, name = maker.file(job["id"])
    long, kinds = length(path)
    assert 31.5 < long < 35 and kinds == {"video", "audio"}
    assert name == "Bind Ace 1v3clutch.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"], check=True)      # plays right through
    fetched = {p for p in stream if "index" in p and "m3u8" not in p and "init" not in p}
    assert not any(f"index{n}." in p for p in fetched for n in (0, 1, 7, 8))        # and only that part was fetched
    assert [p.suffix for p in (tmp_path / "clips").iterdir()] == [".mp4"]


@needs_ffmpeg
def test_a_clip_stops_where_the_stream_does(stream, tmp_path):
    maker = clips.Clips(tmp_path / "clips")
    job = wait(lambda j=maker.ask("123456789", 80, 200, "x"): maker.get(j["id"]))
    assert job["state"] == "done" and 9 < length(maker.file(job["id"])[0])[0] < 13
    late = wait(lambda j=maker.ask("123456789", 500, 520, "x"): maker.get(j["id"]))
    assert late["state"] == "failed" and "isn't in the stream" in late["text"]
    gone = wait(lambda j=maker.ask("999999999", 5, 20, "x"): maker.get(j["id"]))
    assert gone["state"] == "failed" and "deleted" in gone["text"]


@pytest.mark.parametrize("vod, start, end", [
    ("123456789", 0, 301), ("123456789", 10, 11), ("123456789", 20, 10), ("../../etc", 0, 30),
    ("123456789", float("nan"), 30), ("123456789", 0, float("inf"))])
def test_what_cannot_be_asked_for(tmp_path, vod, start, end):
    with pytest.raises(ValueError):
        clips.Clips(tmp_path / "c").ask(vod, start, end, "x")


@needs_ffmpeg
def test_saving_from_a_server(stream, make, box, tmp_path, monkeypatch):
    url, there = box()
    monkeypatch.setattr(app_module, "downloads", lambda: tmp_path / "Downloads")
    here, c = make(mode="server", server_url=url, server_password=PASSWORD)
    for n in (1, 2):
        job = c.post("app/clip", json={"vod": "123456789", "start": 5, "end": 20, "name": "Haven 4K - elani3"}).json()
        assert wait(lambda: c.get("app/clip", params={"id": job["id"]}).json())["state"] == "done"
        saved = c.post("app/clip/save", json={"id": job["id"]}).json()
    assert saved["name"] == "Haven 4K - elani3 (2).mp4"                 # never over the top of another
    assert len(list((tmp_path / "Downloads" / "OtherPOV").glob("*.mp4"))) == 2
    assert httpx.get(f"{url}/app/clip/{job['id']}.mp4").status_code == 401
    with httpx.Client(base_url=url) as web:
        web.post("/login", json={"password": PASSWORD}, headers={"X-OtherPOV": "login"})
        got = web.get(f"/app/clip/{job['id']}.mp4")
        assert got.status_code == 200 and got.content[4:8] == b"ftyp" and "attachment" in got.headers["content-disposition"]
        assert web.get(f"/app/clip/{'0' * 32}.mp4").status_code == 410
    assert c.post("app/clip", json={"vod": "123456789", "start": "a", "end": None}).status_code == 400
    assert c.post("app/clip", json={"vod": "123456789", "start": 0, "end": 400}).json()["error"].startswith("A clip can be up to 5")
