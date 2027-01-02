"""OtherPOV without a window, for a machine that is always on.

The same scanner, searches and settings as the Windows app, answering the app
over the home network, and any phone or computer through its browser. There,
clips open on Twitch, whose player won't load inside a page on a plain address.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
from collections import deque
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .app import App, make_handler
from .settings import Settings

PORT = 8765
PASSWORD_ENV = "OTHERPOV_PASSWORD"
log = logging.getLogger("otherpov")


class FileStore:
    """Keys in a file only this user can read. A server has no key store."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _all(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, name: str) -> str:
        return str(self._all().get(name) or "")

    def set(self, name: str, value: str) -> None:
        with self._lock:
            data = self._all()
            data[name] = value
            part = self.path.with_suffix(".part")
            part.unlink(missing_ok=True)
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                json.dump(data, f)
            part.replace(self.path)


class Notices:
    """What the Windows app should say next time it asks."""

    def __init__(self) -> None:
        self.items: deque[dict[str, Any]] = deque(maxlen=20)

    def __call__(self, title: str, text: str) -> None:
        self.items.append({"id": time.time_ns(), "title": title, "text": text})


def build(folder: Path, password: str, host: str = "0.0.0.0", port: int = PORT,
          runner: Any = None) -> tuple[App, ThreadingHTTPServer]:
    if len(password) < 8:
        raise ValueError(f"Set {PASSWORD_ENV} to a password of at least 8 characters.")
    settings = Settings(folder, FileStore(folder / "keys.json"))
    settings.update(mode="pc")          # it scans here, whatever it was told before
    notices = Notices()
    app = App(settings, notify=notices, runner=runner)
    app.notices = notices.items
    httpd = ThreadingHTTPServer((host, port), make_handler(app, lambda: port, password=password))
    httpd.daemon_threads = True
    return app, httpd


def main() -> None:
    parser = argparse.ArgumentParser(prog="otherpov-server")
    parser.add_argument("--folder", type=Path, default=Path("/var/lib/otherpov"))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)

    from .desktop import set_up_logging

    set_up_logging(args.folder)
    logging.getLogger().addHandler(logging.StreamHandler(sys.stderr))
    try:
        app, httpd = build(args.folder, os.environ.pop(PASSWORD_ENV, ""), args.host, args.port)
    except ValueError as exc:
        sys.exit(str(exc))
    # systemd says SIGTERM; leave the way Ctrl+C does, so files are closed.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=httpd.shutdown).start())

    def leave() -> None:
        app.rest()
        httpd.shutdown()

    # An update asks this way: finish what can't be stopped, then go.
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, lambda *_: app.resting or threading.Thread(target=leave, daemon=True).start())
    log.info("OtherPOV server on %s port %d", socket.gethostname(), args.port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.remember()
        app.stop()


if __name__ == "__main__":
    main()
