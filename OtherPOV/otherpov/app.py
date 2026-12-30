"""The app's own small server: the page, the settings, and the relay.

The page always talks to this, on localhost, whether the scanner is on this PC
or on another machine. That matters for more than tidiness: Twitch's player
only embeds on an https page or on localhost, so relaying is what lets a home
server work without a certificate.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import re
import secrets
import socket
import sys
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from . import __version__, autostart, checks
from .engine import Engine
from .settings import Settings, clean_account, clean_url

log = logging.getLogger(__name__)

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
UI = ROOT / "otherpov" / "ui"
PORT = 47613
MAX_BODY = 64 * 1024
MAX_REPLY = 64 * 1024 * 1024

READS = {"/api/state": (), "/api/clips": ("key",), "/api/job": ("ticket",), "/api/queue": ()}
ICON = re.compile(r"^/api/icon/(map|mapsplash|agent)/[0-9a-fA-F-]{8,40}\.png$")

CSP = "; ".join((
    "default-src 'none'",
    "script-src 'self' https://embed.twitch.tv https://player.twitch.tv",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self'",
    "img-src 'self' data: https://static-cdn.jtvnw.net",
    "connect-src 'self'",
    "frame-src https://player.twitch.tv https://embed.twitch.tv",
    "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
))


class Problem(Exception):
    """Something to tell the person, in a sentence."""

    def __init__(self, message: str, code: int = 400, kind: str = "") -> None:
        super().__init__(message)
        self.code, self.kind = code, kind


class App:
    """The running app: its settings and whichever scanner it is using."""

    def __init__(self, settings: Settings, *, notify: Callable[[str, str], None] | None = None,
                 runner: Callable[..., None] | None = None) -> None:
        self.settings = settings
        self.token = secrets.token_urlsafe(24)
        self.notify = notify or (lambda *_: None)
        self.on_show: Callable[[], None] = lambda: None
        self.engine: Engine | None = None
        self._runner = runner
        self._lock = threading.RLock()
        self._http = httpx.Client(timeout=httpx.Timeout(60, connect=6))
        self.restart()

    def restart(self) -> None:
        """Bring the scanner in line with the settings."""
        with self._lock:
            old, self.engine = self.engine, None
            if old is not None:
                old.stop()
            if self.settings["mode"] == "pc" and self.settings.ready:
                self.engine = Engine(self.settings, self.notify, self._runner)

    def stop(self) -> None:
        with self._lock:
            if self.engine is not None:
                self.engine.stop()
                self.engine = None

    def target(self) -> tuple[str, str]:
        if self.settings["mode"] == "server" and self.settings["server_url"]:
            return self.settings["server_url"], self.settings.secrets.get("server_password")
        engine = self.engine
        if engine is not None:
            return engine.url, engine.password
        raise Problem("Finish setting up first.", 409, "setup")

    def relay(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, bytes]:
        url, password = self.target()
        remote = self.settings["mode"] == "server"
        try:
            with self._http.stream(method, url + path, json=body,
                                   auth=("otherpov", password)) as resp:
                chunks, size = [], 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > MAX_REPLY:
                        raise Problem("The server sent more than the app will read.", 502)
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            log.info("relay %s failed: %s", path, exc)
            raise Problem(
                "Can't reach your server. Check it's on and you're on the same network."
                if remote else "The scanner stopped answering. Restart OtherPOV.",
                502, "offline") from None
        if resp.status_code == 401:
            raise Problem("Your server rejected the password. Update it in Settings.", 502, "password")
        if 300 <= resp.status_code < 400:
            raise Problem("Your server redirected to another address. Use its final address in Settings.", 502, "offline")
        return resp.status_code, b"".join(chunks)

    def status(self) -> dict[str, Any]:
        engine = self.engine
        return {
            "version": __version__,
            "settings": self.settings.public(),
            "autostart": autostart.enabled(),
            "can_autostart": autostart.available(),
            "next_scan": engine.upcoming() if engine else None,
            "waiting_for_game": bool(engine and engine.waiting_for_game),
        }

    # -- what the page may ask for

    def save(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            before = self._scanner_shape()
            self.settings.apply(body)
            if "autostart" in body and autostart.available():
                autostart.set_enabled(bool(body["autostart"]))
            if self._scanner_shape() != before:
                self.restart()
        return self.status()

    def _scanner_shape(self) -> tuple[Any, ...]:
        """Everything a running scanner was built from."""
        s = self.settings
        return (
            s["mode"], json.dumps(s["accounts"][:1]), s["twitch_id"], s["light_cpu"],
            s.secrets.get("henrik_key"), s.secrets.get("twitch_secret"), s.ready,
        )

    def test_pc(self, body: dict[str, Any]) -> dict[str, Any]:
        acct = clean_account(body)
        get = self.settings.secrets.get
        out = {
            "henrik": checks.henrik(
                str(body.get("henrik_key") or "").strip() or get("henrik_key"), acct["riot_id"]),
            "twitch": checks.twitch(
                str(body.get("twitch_id") or "").strip() or self.settings["twitch_id"],
                str(body.get("twitch_secret") or "").strip() or get("twitch_secret")),
        }
        out["ok"] = out["henrik"]["ok"] and out["twitch"]["ok"]
        return out

    def test_server(self, body: dict[str, Any]) -> dict[str, Any]:
        url = clean_url(str(body.get("server_url") or ""))
        password = str(body.get("server_password") or "").strip()
        # The saved password only ever goes back to the server it was saved for.
        if not password and url == self.settings["server_url"]:
            password = self.settings.secrets.get("server_password")
        return checks.server(url, password)

    def search(self, body: dict[str, Any]) -> tuple[int, bytes]:
        acct = clean_account(body)
        queue = self.settings["queue"]
        code, reply = self.relay("POST", "/api/search", {
            "riot_id": acct["riot_id"], "region": acct["region"],
            "mode": queue, "days": self.settings["days"], "fetch": 250, "watch": True,
        })
        if code == 202 and self.engine is not None:
            # Counts as this account's scan, so the timer doesn't repeat it.
            self.settings.mark_scanned(acct["riot_id"], time.time())
        return code, reply


def make_handler(app: App, port: Callable[[], int]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "OtherPOV"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug(fmt, *args)

        def _send(self, code: int, body: bytes, kind: str, cache: str = "no-store") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            if self.close_connection:
                # Said out loud, or the next request is sent down a dead line.
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: Any, code: int = 200) -> None:
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self._send(code, raw, "application/json; charset=utf-8")

        def _allowed(self, *, token: bool) -> bool:
            """Only this page may use this server.

            The Host check stops a website that has pointed its own name at
            127.0.0.1; the token stops one that simply posts here.
            """
            if self.headers.get("Host") not in (f"localhost:{port()}", f"127.0.0.1:{port()}"):
                return False
            if not token:
                return True
            return secrets.compare_digest(self.headers.get("X-OtherPOV", ""), app.token)

        def _handle(self, work: Callable[[str], None], *, token: bool) -> None:
            route = urlsplit(self.path).path
            if not self._allowed(token=token):
                self.close_connection = True
                # Read what was sent first, or the refusal is lost with it.
                self.rfile.read(min(int(self.headers.get("Content-Length") or 0), MAX_BODY))
                self._json({"error": "not allowed"}, 403)
                return
            try:
                work(route)
            except Problem as exc:
                self._json({"error": str(exc), "kind": exc.kind}, exc.code)
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True
            except Exception:
                log.exception("%s %s failed", self.command, route)
                self._json({"error": "Something went wrong inside OtherPOV."}, 500)

        def do_GET(self) -> None:  # noqa: N802
            route = urlsplit(self.path).path
            open_route = route == "/" or route.startswith("/ui/") or bool(ICON.match(route))
            self._handle(self._get, token=not open_route)

        def _get(self, route: str) -> None:
            if route == "/":
                page = (UI / "index.html").read_text(encoding="utf-8")
                self._send(200, page.replace("{{token}}", app.token).encode(),
                           "text/html; charset=utf-8")
            elif route.startswith("/ui/"):
                name = route[4:]
                if name not in {p.name for p in UI.iterdir()} or name == "index.html":
                    raise Problem("no such file", 404)
                kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
                kind = {"js": "text/javascript", "css": "text/css", "woff2": "font/woff2"}.get(
                    name.rpartition(".")[2], kind)
                self._send(200, (UI / name).read_bytes(), kind)
            elif ICON.match(route):
                code, body = app.relay("GET", route)
                if code != 200 or not body.startswith(b"\x89PNG"):
                    raise Problem("no artwork", 404)
                self._send(200, body, "image/png", "private, max-age=604800")
            elif route in READS:
                asked = parse_qs(urlsplit(self.path).query)
                query = {k: asked[k][0] for k in READS[route] if k in asked}
                code, body = app.relay("GET", route + (f"?{urlencode(query)}" if query else ""))
                self._json(body, code)
            elif route == "/app/status":
                self._json(app.status())
            elif route == "/app/licences":
                folder = ROOT / "licenses"
                self._json([{"name": p.stem, "text": p.read_text(encoding="utf-8", errors="replace")}
                            for p in sorted(folder.glob("*.txt"))])
            else:
                raise Problem("no such page", 404)

        def do_POST(self) -> None:  # noqa: N802
            self._handle(self._post, token=True)

        def _post(self, route: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self.close_connection = True
                raise Problem("too large", 413)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise Problem("expected an object")
            if route == "/app/settings":
                self._json(app.save(body))
            elif route == "/app/test/pc":
                self._json(app.test_pc(body))
            elif route == "/app/test/server":
                self._json(app.test_server(body))
            elif route == "/app/show":
                app.on_show()
                self._json({"ok": True})
            elif route == "/api/search":
                code, reply = app.search(body)
                self._json(reply, code)
            elif route == "/api/cancel":
                code, reply = app.relay("POST", route, {"ticket": str(body.get("ticket") or "")})
                self._json(reply, code)
            else:
                raise Problem("no such page", 404)

    return Handler


def serve(app: App, port: int = PORT) -> tuple[ThreadingHTTPServer, str]:
    with socket.socket() as probe:
        probe.settimeout(0.3)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            port = 0  # something else has it; any free one will do
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", port), make_handler(app, lambda: httpd.server_address[1]))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="app").start()
    # The name and not the number: Twitch's player accepts "localhost" as a
    # parent and refuses an address.
    return httpd, f"http://localhost:{httpd.server_address[1]}/"
