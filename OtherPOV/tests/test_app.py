import json
import os
import threading
import time
from http.server import ThreadingHTTPServer

import httpx
import pytest

from clipsvalorant import web
from clipsvalorant.config import Config
from otherpov import app as app_module
from otherpov import checks, engine
from otherpov.app import App, serve
from otherpov.settings import MemoryStore, Settings, clean_url

from . import demo

KEY, SECRET, PASSWORD = "HDEV-test-key", "twitch-test-secret", "server-test-password"


@pytest.fixture
def make(tmp_path):
    """An app and a client for it, set up however the test wants."""
    open_ones = []

    def go(runner=None, **settings):
        store = Settings(tmp_path / "home", MemoryStore())
        for name in ("henrik_key", "twitch_secret", "server_password"):
            if name in settings:
                store.secrets.set(name, settings.pop(name))
        store.update(**settings)
        app = App(store, runner=runner)
        httpd, url = serve(app, 0)
        client = httpx.Client(base_url=url, headers={"X-OtherPOV": app.token}, timeout=20)
        open_ones.append((app, httpd, client))
        return app, client

    yield go
    for app, httpd, client in open_ones:
        client.close(); app.stop(); httpd.shutdown(); httpd.server_close()


PC = dict(mode="pc", accounts=[{"riot_id": "Tester#0001", "region": "eu"}], henrik_key=KEY,
          twitch_id="abc", twitch_secret=SECRET, every_hours=0)


@pytest.fixture
def remote(tmp_path):
    """The scanner as it runs on a server: its own process's idea of a password."""
    cfg = Config("k", "Tester", "0001", "eu", tmp_path / "remote" / "ui-tester-0001.db", "a", "b")
    demo.build(cfg.db_path)
    os.environ[web.PASSWORD_ENV] = PASSWORD
    asked = []

    def runner(cfg, job, **options):
        asked.append((job.riot_id, options)); job.state = "done"; job.finished = time.time()

    state = web.State(cfg=cfg, runner=runner)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(state))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", asked
    httpd.shutdown(); httpd.server_close(); state.close(); os.environ.pop(web.PASSWORD_ENV, None)


def test_new_install_is_not_ready(make):
    _, c = make()
    assert c.get("app/status").json()["settings"]["ready"] is False
    got = c.get("api/state")
    assert got.status_code == 409 and got.json()["kind"] == "setup"


def test_pc_mode_shows_stored_clips(make, tmp_path):
    demo.build(tmp_path / "home" / "data" / "ui-tester-0001.db")
    _, c = make(**PC)
    accounts = c.get("api/state").json()["accounts"]
    assert [a["riot_id"] for a in accounts] == ["Tester#0001"]
    groups = c.get("api/clips", params={"key": accounts[0]["key"]}).json()["groups"]
    assert len(groups) == 6 and groups[0]["clips"] and groups[0]["positions"]


def test_server_mode_reads_and_scans_through_the_server(make, remote):
    url, asked = remote
    app, c = make(mode="server", server_url=url, server_password=PASSWORD, queue="any", days=7)
    assert app.engine is None
    assert len(c.get("api/clips", params={"key": "ui-tester-0001"}).json()["groups"]) == 6
    assert c.get(f"api/icon/map/{demo.MAP_ID}.png").content.startswith(b"\x89PNG")
    got = c.post("api/search", json={"riot_id": "Someone#EUW", "region": "eu"})
    assert got.status_code == 202
    time.sleep(0.3)
    assert asked[0][0] == "Someone#EUW" and asked[0][1]["mode"] is None and asked[0][1]["days"] == 7


def test_server_problems_are_told_apart(make, remote):
    url, _ = remote
    _, c = make(mode="server", server_url=url, server_password="wrong")
    assert c.get("api/state").json()["kind"] == "password"
    _, c = make(mode="server", server_url="http://127.0.0.1:9")
    assert c.get("api/state").json()["kind"] == "offline"


def test_checking_a_server(remote):
    url, _ = remote
    assert checks.server(url, PASSWORD) == {"ok": True, "accounts": 1, "has_twitch": True}
    assert checks.server(url, "no")["field"] == "server_password"
    assert checks.server("http://127.0.0.1:9", "")["field"] == "server_url"


def test_saved_password_only_goes_to_its_own_server(make, monkeypatch):
    app, c = make(mode="server", server_url="http://10.0.0.2:8765", server_password=PASSWORD)
    sent = []
    monkeypatch.setattr(app_module.checks, "server", lambda url, pw: sent.append((url, pw)) or {"ok": True})
    c.post("app/test/server", json={"server_url": "http://evil.example"})
    c.post("app/test/server", json={"server_url": "10.0.0.2:8765"})
    assert sent == [("http://evil.example", ""), ("http://10.0.0.2:8765", PASSWORD)]


def test_secrets_never_reach_the_page_or_the_file(make, tmp_path):
    _, c = make(**PC, server_password=PASSWORD)
    c.post("app/settings", json={"henrik_key": KEY, "queue": "any"})
    seen = c.get("app/status").text + c.get("api/state").text + (tmp_path / "home" / "settings.json").read_text()
    for secret in (KEY, SECRET, PASSWORD):
        assert secret not in seen
    assert c.get("app/status").json()["settings"]["saved"]["henrik_key"] is True


def test_blank_secret_keeps_the_saved_one(make):
    app, c = make(**PC)
    c.post("app/settings", json={"henrik_key": "", "twitch_secret": " "})
    assert app.settings.secrets.get("henrik_key") == KEY


def test_other_websites_cannot_use_it(make):
    app, c = make(**PC)
    assert c.get("api/state", headers={"X-OtherPOV": "guess"}).status_code == 403
    assert c.post("app/settings", json={"queue": "any"}, headers={"X-OtherPOV": ""}).status_code == 403
    assert c.get("", headers={"Host": "evil.example"}).status_code == 403
    assert app.settings["queue"] == "competitive"


def test_only_its_own_files_are_served(make):
    _, c = make()
    assert c.get("ui/style.css").status_code == 200
    for bad in ("ui/..%2fapp.py", "ui/index.html", "ui/nope"):
        assert c.get(bad).status_code == 404


def test_bad_settings_are_refused(make):
    _, c = make()
    for body in ({"mode": "cloud"}, {"accounts": [{"riot_id": "NoTag"}]}, {"every_hours": 1}, {"server_url": "ftp://x"}):
        got = c.post("app/settings", json=body)
        assert got.status_code == 400 and got.json()["error"]


@pytest.mark.parametrize("typed, want", [
    ("192.168.1.50:8765", "http://192.168.1.50:8765"), ("https://pov.home/", "https://pov.home"), ("http://box:80/x?y", "http://box:80")])
def test_addresses(typed, want):
    assert clean_url(typed) == want


def test_switching_modes_starts_and_stops_the_scanner(make, remote):
    url, _ = remote
    app, c = make(**PC)
    assert app.engine is not None
    c.post("app/settings", json={"mode": "server", "server_url": url, "server_password": PASSWORD})
    assert app.engine is None
    c.post("app/settings", json={"mode": "pc"})
    assert app.engine is not None and c.get("api/state").status_code == 200


def test_changing_a_display_setting_leaves_a_scan_alone(make):
    app, c = make(**PC)
    running = app.engine
    c.post("app/settings", json={"notify": False, "days": 7})
    assert app.engine is running


def timed(make, tmp_path, monkeypatch, playing=False, **extra):
    ran = []

    def runner(cfg, job, **options):
        ran.append((job.riot_id, options["mode"]))
        demo.build(web.config_for(cfg, job.riot_id).db_path, *job.riot_id.split("#"), matches=2)
        job.finished = time.time(); job.state = "done"

    monkeypatch.setattr(engine, "game_running", lambda: playing)
    app, _ = make(runner=runner, **{**PC, "every_hours": 6, **extra})
    said = []
    app.engine.notify = lambda *a: said.append(a)
    return app, ran, said


def test_timed_scan_runs_once_and_notifies(make, tmp_path, monkeypatch):
    app, ran, said = timed(make, tmp_path, monkeypatch)
    app.engine.tick(time.time())
    assert ran == []  # not in the first minute
    app.engine.tick(time.time() + 120)
    app.engine.tick(time.time() + 120)
    assert ran == [("Tester#0001", "competitive")]
    assert said == [("New clips found", "2 new streams from Tester#0001's matches")]


def test_timed_scan_waits_for_the_game(make, tmp_path, monkeypatch):
    app, ran, _ = timed(make, tmp_path, monkeypatch, playing=True)
    app.engine.tick(time.time() + 120)
    assert ran == [] and app.engine.waiting_for_game
    app.settings.update(pause_in_game=False)
    app.engine.tick(time.time() + 120)
    assert len(ran) == 1


def test_accounts_never_share_a_database(make, monkeypatch, tmp_path):
    app, _, _ = timed(make, tmp_path, monkeypatch)
    a = web.config_for(app.engine.cfg, "Tester#0001").db_path
    b = web.config_for(app.engine.cfg, "Other#0002").db_path
    assert a != b and a.name == "ui-tester-0001.db"


def test_settings_survive_a_restart(tmp_path):
    s = Settings(tmp_path, MemoryStore()); s.apply({"mode": "server", "server_url": "box:1"})
    assert Settings(tmp_path, MemoryStore())["server_url"] == "http://box:1"
    (tmp_path / "settings.json").write_text("{broken")
    assert Settings(tmp_path, MemoryStore())["mode"] == ""
    assert json.loads(json.dumps(s.public()))["ready"] is True


def test_a_manual_scan_counts_for_the_timer(make):
    def runner(cfg, job, **_):
        job.finished = time.time(); job.state = "done"

    app, c = make(runner=runner, **{**PC, "every_hours": 6})
    assert c.post("api/search", json={"riot_id": "Tester#0001", "region": "eu"}).status_code == 202
    assert app.engine.upcoming() > time.time() + 5 * 3600
