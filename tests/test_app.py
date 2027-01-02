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
def box(tmp_path):
    """A real server, empty or set up."""
    from otherpov import server
    asked, open_ones = [], []

    def runner(cfg, job, **options):
        asked.append((job.riot_id, options)); job.state = "done"; job.finished = time.time()

    def go(ready=True):
        folder = tmp_path / f"server{len(open_ones)}"
        folder.mkdir()
        if ready:
            store = server.FileStore(folder / "keys.json")
            store.set("henrik_key", KEY); store.set("twitch_secret", SECRET)
            (folder / "settings.json").write_text(json.dumps({
                "accounts": PC["accounts"], "twitch_id": "abc", "every_hours": 0, "record": "off", "older": False}))
            demo.build(folder / "data" / "ui-tester-0001.db")
        app, httpd = server.build(folder, PASSWORD, "127.0.0.1", 0, runner=runner)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        open_ones.append((app, httpd))
        app.asked = asked
        return f"http://127.0.0.1:{httpd.server_address[1]}", app
    yield go
    for app, httpd in open_ones:
        httpd.shutdown(); httpd.server_close(); app.stop()


@pytest.fixture
def remote(box):
    url, app = box()
    return url, app.asked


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
    app, c = make(mode="server", server_url=url, server_password=PASSWORD)
    assert c.post("app/settings", json={"queue": "any", "days": 7}).json()["settings"]["days"] == 7
    assert app.settings["days"] == 14           # that one is the server's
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
    got = checks.server(url, PASSWORD)
    assert got["ok"] and got["ready"]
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
    for body in ({"mode": "cloud"}, {"accounts": [{"riot_id": "NoTag"}]}, {"every_hours": 2}, {"server_url": "ftp://x"}):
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


def timed(make, tmp_path, monkeypatch, **extra):
    ran = []

    def runner(cfg, job, **options):
        ran.append((job.riot_id, options["mode"]))
        demo.build(web.config_for(cfg, job.riot_id).db_path, *job.riot_id.split("#"), matches=2)
        job.finished = time.time(); job.state = "done"

    app, _ = make(runner=runner, **{**PC, "every_hours": 6, **extra})
    said = []
    app.engine.notify = lambda *a: said.append(a)
    monkeypatch.setattr(app.engine, "_newest", lambda acct: "")
    return app, ran, said


def test_timed_scan_runs_once_and_notifies(make, tmp_path, monkeypatch):
    app, ran, said = timed(make, tmp_path, monkeypatch)
    app.engine.tick(time.time())
    assert ran == []  # not in the first minute
    app.engine.tick(time.time() + 120)
    app.engine.tick(time.time() + 120)
    assert ran == [("Tester#0001", "competitive")]
    assert said == [("New clips found", "2 new streams from Tester#0001's matches")]


def test_scans_keep_to_the_time_chosen(make, tmp_path, monkeypatch):
    app, ran, _ = timed(make, tmp_path, monkeypatch, every_hours=1, twitch_id="")
    e, now = app.engine, time.time()
    for after, scans in ((120, 1), (1900, 1), (3500, 1), (3800, 2)):
        e.tick(now + after)
        assert len(ran) == scans


def test_when_scoreboards_are_kept(make, monkeypatch):
    every = []
    monkeypatch.setattr(engine.povs.Recorder, "run", lambda self, go, nap, often: every.append(often()))
    app, c = make(**PC)
    seen = []
    for when in ("often", "always", "off"):
        assert c.post("app/settings", json={"record": when}).status_code == 200
        seen.append(app.engine.recording())
    assert seen == [True, True, False]
    assert c.post("app/settings", json={"record": "playing"}).status_code == 400


def test_an_old_choice_is_carried_over(tmp_path):
    (tmp_path / "settings.json").write_text('{"record": "playing"}')
    assert Settings(tmp_path, MemoryStore())["record"] == "always"


def test_nothing_looks_for_the_game():
    from pathlib import Path
    code = "".join(p.read_text() for p in Path(engine.__file__).parent.glob("*.py")).lower()
    assert "valorant-win64" not in code and "tasklist" not in code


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


def release(tag="v9.0.0", data=b"MZ setup", digest=None, name="OtherPOV-Setup.exe", url=None):
    import hashlib
    from otherpov.updates import FILES
    asset = {"name": name, "browser_download_url": url or FILES + "v9.0.0/" + name,
             "digest": digest or "sha256:" + hashlib.sha256(data).hexdigest()}

    def answer(request):
        if request.url.host == "api.github.com":
            return httpx.Response(200, json={"tag_name": tag, "assets": [asset]}) if tag else httpx.Response(404)
        return httpx.Response(200, content=data)

    return httpx.Client(transport=httpx.MockTransport(answer))


def updater(tmp_path, installed="", **kw):
    from otherpov.updates import Updater
    ran = []
    u = Updater(tmp_path / "up", http=release(**kw), launch=lambda p, sha: ran.append(p.read_bytes()), installed=lambda: installed)
    u.on_quit = lambda: ran.append("quit")
    return u, ran


def finish(u):
    for _ in range(100):
        if u.state not in ("downloading", "installing"):
            return
        time.sleep(0.02)


def test_an_update_is_downloaded_checked_and_run(tmp_path):
    u, ran = updater(tmp_path)
    assert u.check() and u.version == "9.0.0" and u.can_install
    assert u.install()
    finish(u)
    assert ran == [b"MZ setup", "quit"]


def test_a_damaged_update_is_not_run(tmp_path):
    u, ran = updater(tmp_path, digest="sha256:" + "0" * 64)
    u.check(); u.install(); finish(u)
    assert ran == [] and u.state == "failed" and "checksum" in u.message
    assert not any((tmp_path / "up").iterdir())


@pytest.mark.parametrize("kw", [{"name": "OtherPOV-Windows.zip"}, {"digest": "none"}, {"url": "https://evil.example/OtherPOV-Setup.exe"}])
def test_anything_else_only_links_to_the_release(tmp_path, kw):
    u, ran = updater(tmp_path, **kw)
    assert u.check() and u.version == "9.0.0" and not u.can_install and not u.install()


@pytest.mark.parametrize("tag", ["0.6.1", "v0.0.9", "nightly", None])
def test_nothing_newer_says_nothing(tmp_path, tag):
    u, _ = updater(tmp_path, tag=tag)
    assert u.check() and u.version == ""


def test_looking_back_thirty_days(make, tmp_path):
    from clipsvalorant import db
    from clipsvalorant.sweep import matches_due
    app, c = make(**PC)
    c.post("app/settings", json={"days": 30})
    assert app.settings["days"] == 30
    path = tmp_path / "old.db"
    demo.build(path, matches=1)
    now = int(time.time())
    with db.session(path) as conn:
        conn.execute("DELETE FROM encounter")
        conn.execute("UPDATE match SET started_at_epoch = ?", (now - 25 * 86400,))
        assert matches_due(conn, since_epoch=now - 30 * 86400, need_highlight=False)[0] == ["m0"]


def test_a_mislabelled_release_is_not_offered_twice(tmp_path):
    import hashlib
    u, _ = updater(tmp_path, installed=hashlib.sha256(b"MZ setup").hexdigest())
    assert u.check() and u.version == ""


def test_rank_icons_are_fetched_once(make):
    app, c = make()
    asked = []
    app._http = httpx.Client(transport=httpx.MockTransport(
        lambda r: asked.append(r.url.path) or httpx.Response(200, content=b"\x89PNG....")))
    for _ in range(2):
        assert c.get("icon/rank/21.png").content == b"\x89PNG...."
    assert len(asked) == 1 and asked[0].endswith("/21/largeicon.png")
    assert c.get("icon/rank/99.png").status_code == 404


def test_the_log_can_be_copied_without_the_keys(make):
    app, c = make(**PC)
    (app.settings.folder / "otherpov.log").write_text(f"one\nsent {KEY} and {SECRET}\nHTTP Request: GET x\n")
    text = c.get("app/log").json()["text"]
    assert "one" in text and "[hidden]" in text and KEY not in text and SECRET not in text and "HTTP" not in text


def test_each_setting_goes_to_its_own_side(make, box):
    url, there = box()
    here, c = make(**{**PC, "mode": "server"}, server_url=url, server_password=PASSWORD)
    got = c.post("app/settings", json={"every_hours": 3, "notify": False, "henrik_key": "HDEV-new"}).json()
    assert got["settings"]["every_hours"] == 3 and got["settings"]["notify"] is False
    assert there.settings["every_hours"] == 3 and there.settings["notify"] is True
    assert here.settings["every_hours"] == 0 and here.settings.secrets.get("henrik_key") == KEY
    assert there.settings.secrets.get("henrik_key") == "HDEV-new" and "HDEV" not in json.dumps(got)
    c.post("app/settings", json={"mode": "pc"})
    assert here.engine is not None and there.settings["mode"] == "pc"


def test_the_server_keeps_strangers_out(box):
    url, _ = box()
    auth, mark = ("otherpov", PASSWORD), {"X-OtherPOV": "app"}
    assert httpx.get(url + "/app/status").status_code == 401
    assert httpx.get(url + "/app/status", auth=("otherpov", "nope"), headers=mark).status_code == 401
    assert httpx.get(url + "/app/status", auth=auth).status_code == 401      # a web page can't add the header
    assert httpx.get(url + "/app/status", auth=auth, headers=mark).status_code == 200
    for route in ("app/show", "app/move", "app/update/install", "app/test/server"):
        assert httpx.post(f"{url}/{route}", json={}, auth=auth, headers=mark).status_code == 404
    assert httpx.put(url + "/app/import/ui-x.db", content=b"SQLite format 3\x00", auth=auth, headers=mark).status_code == 409


def test_moving_to_a_new_server(make, box, tmp_path):
    url, there = box(ready=False)
    demo.build(tmp_path / "home" / "data" / "ui-tester-0001.db")
    here, c = make(**PC, days=30, not_searched=["friend#1"])
    here.engine.index.mark_looked("ui-tester-0001", "m0", "v1")
    got = c.post("app/settings", json={"mode": "server", "server_url": url, "server_password": PASSWORD}).json()
    assert got["settings"]["ready"] is False and got["movable"]
    c.post("app/move", json={})
    for _ in range(100):
        got = c.get("app/status").json()
        if got["moving"]["state"] != "running":
            break
        time.sleep(.1)
    assert got["moving"]["state"] == "done", got["moving"]
    assert got["settings"]["ready"] and got["settings"]["days"] == 30 and got["settings"]["not_searched"] == ["friend#1"]
    assert there.settings.secrets.get("henrik_key") == KEY
    if os.name != "nt":         # Windows has no such thing, and the server never runs there
        assert (there.settings.folder / "keys.json").stat().st_mode & 0o077 == 0
    assert there.engine.index.looked("ui-tester-0001", "m0") == {"v1"}
    assert len(c.get("api/clips", params={"key": "ui-tester-0001"}).json()["groups"]) == 6
    assert c.post("app/move", json={}).status_code == 409       # never over the top of one in use


def test_a_server_refuses_odd_files(box):
    url, there = box(ready=False)
    ask = dict(auth=("otherpov", PASSWORD), headers={"X-OtherPOV": "app"})
    assert httpx.put(url + "/app/import/ui-a.db", content=b"not a database at all", **ask).status_code == 400
    for name in ("..%2f..%2fkeys.json", "keys.json", "a/b.db", ".db"):
        assert httpx.put(f"{url}/app/import/{name}", content=b"SQLite format 3\x00", **ask).status_code == 404
    assert not list((there.settings.folder / "data").glob("*")) if (there.settings.folder / "data").exists() else True


def test_an_unreachable_server_still_opens_the_app(make):
    _, c = make(mode="server", server_url="http://127.0.0.1:9", server_password="x")
    got = c.get("app/status").json()
    assert got["offline"] and got["settings"]["ready"]


def test_news_from_the_server(make, box):
    url, there = box()
    _, c = make(mode="server", server_url=url, server_password=PASSWORD)
    there.engine.notify("New clips found", "one more")
    assert c.get("app/status").json().get("notices", [])[-1]["text"] == "one more"


def test_a_browser_logs_in_once(box):
    import re
    url, there = box()
    with httpx.Client(base_url=url) as c:
        first = c.get("/")
        assert "password" in first.text and "otherpov-token" not in first.text and KEY not in first.text
        assert c.get("/ui/style.css").status_code == 200 and c.get("/ui/index.html").status_code == 404
        assert c.get("/app/status").status_code == 401 and c.get("/api/state").status_code == 401
        assert c.post("/login", json={"password": PASSWORD}).status_code == 403          # another site's form
        mark = {"X-OtherPOV": "login"}
        assert c.post("/login", json={"password": "nope"}, headers=mark).status_code == 401
        got = c.post("/login", json={"password": PASSWORD}, headers=mark)
        assert got.status_code == 200 and "HttpOnly" in got.headers["set-cookie"] and "SameSite=Strict" in got.headers["set-cookie"]
        page = c.get("/").text
        token = re.search('otherpov-token" content="([^"]+)"', page)[1]
        assert PASSWORD not in page and 'otherpov-web" content="1"' in page
        assert c.get("/app/status").status_code == 401                                   # the cookie alone isn't enough
        ask = {"X-OtherPOV": token}
        assert c.get("/app/status", headers=ask).status_code == 200
        assert len(c.get("/api/clips", params={"key": "ui-tester-0001"}, headers=ask).json()["groups"]) == 6
        assert c.post("/app/settings", json={"days": 7, "mode": "server"}, headers=ask).json()["settings"]["mode"] == "pc"
        assert there.settings["days"] == 7
        until, mark_ = c.cookies["otherpov"].split(".")
        for forged in (f"{int(until) + 1}.{mark_}", f"1.{mark_}", "x.y", "", f"{until}.é"):
            raw = {"Cookie": f"otherpov={forged}".encode("latin-1"), "X-OtherPOV": token}
            assert httpx.get(url + "/app/status", headers=raw).status_code == 401


def test_guessing_the_password_is_slowed(box):
    url, _ = box()
    tries = [httpx.post(url + "/login", json={"password": f"guess{n}"}, headers={"X-OtherPOV": "login"}).status_code for n in range(12)]
    assert tries == [401] * 10 + [429] * 2


def test_the_window_has_no_login(make):
    _, c = make(**PC)
    assert c.post("login", json={"password": "x"}).status_code == 404
    assert 'otherpov-web" content=""' in c.get("").text


def test_behind_a_relay(box):
    url, _ = box()
    def login(password, who):
        return httpx.post(url + "/login", json={"password": password}, headers={
            "X-OtherPOV": "login", "X-Forwarded-Proto": "https", "X-Forwarded-For": f"9.9.9.9, {who}"})
    assert [login("no", "1.1.1.1").status_code for _ in range(11)][-1] == 429
    got = login(PASSWORD, "2.2.2.2")            # a stranger's guesses don't lock anybody else out
    assert got.status_code == 200 and "; Secure" in got.headers["set-cookie"]


def test_saying_an_uncertain_stream_is_mine(make, box, monkeypatch):
    """From a browser's or the app's page, through to the server, and back again."""
    from clipsvalorant import resolve
    url, theirs = box()
    asked = []
    monkeypatch.setattr(theirs.engine, "ask", asked.append)
    _, c = make(mode="server", server_url=url, server_password=PASSWORD)
    groups = lambda: {g["match_id"]: g for g in c.get("api/clips", params={"key": "ui-tester-0001"}).json()["groups"]}
    before = groups()["m3"]
    assert before["verdict"] == "likely" and before["said"] is False
    say = lambda gid, yes: c.post("app/mine", json={"key": "ui-tester-0001", "id": gid, "yes": yes}).status_code
    assert say(before["id"], True) == 200
    assert groups()["m3"]["verdict"] == "confirmed" and groups()["m3"]["said"] is True
    assert asked == [before["channel"]]
    path = theirs.engine.state.data_dir / "ui-tester-0001.db"
    from clipsvalorant import db
    with db.session(path) as conn:              # a later scan re-reads every verdict
        resolve.restate_verdicts(conn)
        assert conn.execute("SELECT verdict FROM encounter WHERE match_id = 'm3'").fetchone()[0] == "confirmed"
    assert groups()["m3"]["said"] is True
    assert say(groups()["m3"]["id"], False) == 200 and groups()["m3"]["verdict"] == "likely"
    for body in ({"id": "m3:nobody"}, {"id": "junk"}, {"key": "../../x"}):
        got = c.post("app/mine", json={"key": "ui-tester-0001", "id": before["id"], "yes": True, **body})
        assert got.status_code >= 400 and "isn't in your list" in got.json()["error"]
    assert groups()["m3"]["verdict"] == "likely"


def test_updates_install_themselves_only_when_nobody_would_notice(make, tmp_path):
    from otherpov import updates
    app, c = make(**PC)
    app.updater, ran = updater(tmp_path)
    app.updater.check()
    seen = [False]
    app.out_of_sight = lambda: seen[0]
    assert not app.update_now()                         # off unless asked for
    assert c.post("app/settings", json={"auto_update": True}).status_code == 200
    assert not app.update_now()                         # the window is open
    seen[0] = True
    app.engine.scanning = lambda: True
    assert not app.update_now()
    app.engine.scanning = lambda: False
    app.settings.update(skip_version="9.0.0")
    assert not app.update_now()
    app.settings.update(skip_version="")
    stopped = threading.Event()
    app.updater.on_quit = lambda: (ran.append("quit"), stopped.set())
    waits = []
    stopped_wait = type("E", (), {"wait": lambda self, s: waits.append(s) or stopped.wait(.05) or len(waits) > 40})()
    app.updater.watch(lambda: True, stopped_wait, app.update_now)
    assert ran == [b"MZ setup", "quit"] and app.updater.quiet
    assert not app.update_now()                         # that one has had its chance
    quiet, asked = updates.command(tmp_path, "ab", True), updates.command(tmp_path, "ab", False)
    assert "/VERYSILENT" in quiet and "/open=--hidden" in quiet and "/open=--hidden" not in asked


def test_the_pc_and_the_server_update_separately(make, box):
    url, theirs = box()
    app, c = make(mode="server", server_url=url, server_password=PASSWORD)
    c.post("app/settings", json={"auto_update": True, "update_server": True})
    assert app.settings["auto_update"] and not app.settings["update_server"]
    assert theirs.settings["update_server"] and not theirs.settings["auto_update"]
    assert '"update_server": true' in (theirs.settings.path).read_text()    # as the nightly script looks for it
    got = c.get("app/status").json()["settings"]
    assert got["auto_update"] and got["update_server"]


def test_a_finished_match_brings_a_scan_forward(make, tmp_path, monkeypatch):
    app, ran, _ = timed(make, tmp_path, monkeypatch)
    e, now, asked = app.engine, time.time(), []
    newest = ["m0"]
    monkeypatch.setattr(e, "_newest", lambda acct: asked.append(1) or newest[0])
    e.tick(now + 120)
    assert len(ran) == 1                    # the timed one
    from clipsvalorant import db, web
    with db.session(web.config_for(e.cfg, "Tester#0001").db_path) as conn:
        newest[0] = conn.execute("SELECT id FROM match").fetchone()[0]
    e.tick(now + 500)
    e.tick(now + 1000)
    assert len(ran) == 1                    # already has that one
    newest[0] = "brand-new"
    e.tick(now + 1400)
    assert len(ran) == 1                    # gives Twitch a moment
    e.tick(now + 1720)
    assert len(ran) == 2
    for later in range(2000, 6000, 20):     # still not in the database, but once is enough
        e.tick(now + later)
    assert len(ran) == 2
    assert len(asked) < 25
    newest[0] = "another"
    app.settings.update(every_hours=0)
    e.tick(now + 7000); e.tick(now + 7400)
    assert len(ran) == 2                    # automatic scans are off

    def busy(acct):
        raise RuntimeError("429")
    app.settings.update(every_hours=6)
    monkeypatch.setattr(e, "_newest", busy)
    e.tick(now + 8000)
    assert len(ran) == 2
