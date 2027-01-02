"""The window, the tray icon, and starting and stopping."""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import sys
import threading
import webbrowser
from pathlib import Path

import httpx

from . import autostart
from .app import ROOT, App, serve
from .settings import MemoryStore, Settings, home

log = logging.getLogger("otherpov")


def set_up_logging(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        folder / "otherpov.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)
    # Its request lines carry whole URLs, which is more than a log needs.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def set_up_tools() -> None:
    """Put the bundled ffmpeg and yt-dlp where the scanner will find them."""
    bundled = ROOT / "bin"
    if bundled.is_dir():
        os.environ["PATH"] = str(bundled) + os.pathsep + os.environ.get("PATH", "")
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()), 0x00004000)


def already_running(folder: Path) -> bool:
    """If a copy is open, bring it forward."""
    try:
        running = json.loads((folder / "running.json").read_text(encoding="utf-8"))
        resp = httpx.post(f"{running['url']}app/show", json={}, timeout=2,
                          headers={"X-OtherPOV": running["token"]})
        return resp.status_code == 200
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError, httpx.InvalidURL):
        return False


def tray_image():
    from PIL import Image

    return Image.open(ROOT / "otherpov" / "ui" / "icon.png")


class Desktop:
    def __init__(self, app: App, url: str) -> None:
        self.app, self.url = app, url
        self.window = None
        self.tray = None
        self.quitting = False
        self.hidden = False

    def show(self, *_: object) -> None:
        if self.window is not None:
            self.hidden = False
            self.window.show()
            self.window.restore()

    def notify(self, title: str, text: str) -> None:
        if self.tray is not None:
            self.tray.notify(text, title)

    def quit(self, *_: object) -> None:
        self.quitting = True
        if self.tray is not None:
            self.tray.stop()
        if self.window is not None:
            self.window.destroy()

    def closing(self) -> bool | None:
        if self.quitting or self.tray is None or not self.app.settings["keep_in_tray"]:
            return None
        # Hidden from another thread: the window is still inside its own
        # close handler here and must finish refusing before it is touched.
        self.hidden = True
        threading.Timer(0.05, self.window.hide).start()
        return False

    def start_tray(self) -> None:
        import pystray

        menu = pystray.Menu(
            pystray.MenuItem("Open OtherPOV", self.show, default=True),
            pystray.MenuItem("Quit", self.quit),
        )
        self.tray = pystray.Icon("OtherPOV", tray_image(), "OtherPOV", menu)
        self.tray.run_detached()

    def run(self, hidden: bool) -> None:
        import webview

        try:
            self.start_tray()
        except Exception:
            # No tray means closing the window has to close the app, or there
            # would be no way back to it. `closing` checks for exactly this.
            log.exception("no tray icon")
            self.tray = None
        self.hidden = hidden and self.tray is not None
        self.window = webview.create_window(
            "OtherPOV", self.url, width=1420, height=900, min_size=(1040, 680),
            background_color="#0c0d0f", hidden=self.hidden,
        )
        self.window.events.closing += self.closing
        webview.start(
            gui="edgechromium" if sys.platform == "win32" else None,
            private_mode=False, storage_path=str(self.app.settings.folder / "webview"),
        )
        self.quitting = True
        if self.tray is not None:
            self.tray.stop()


def main() -> None:
    parser = argparse.ArgumentParser(prog="OtherPOV")
    parser.add_argument("--hidden", action="store_true", help="start in the tray")
    parser.add_argument("--browser", action="store_true", help="use the default browser, no window")
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    folder = home()
    set_up_logging(folder)
    set_up_tools()
    if args.self_test:
        sys.exit(self_test())
    if already_running(folder):
        return

    settings = Settings(folder)
    app = App(settings)
    httpd, url = serve(app)
    marker = folder / "running.json"
    marker.write_text(json.dumps({"url": url, "token": app.token}), encoding="utf-8")
    try:
        if args.browser:
            webbrowser.open(url)
            threading.Event().wait()
        else:
            desk = Desktop(app, url)
            app.on_show, app.notify = desk.show, desk.notify
            app.updater.on_quit = desk.quit
            app.out_of_sight = lambda: desk.hidden
            app.watch_for_updates()
            app.watch_server()
            if autostart.enabled():
                autostart.set_enabled(True)     # in case the app has moved
            if app.engine is not None:
                app.engine.notify = desk.notify
            desk.run(args.hidden)
    except KeyboardInterrupt:
        pass
    finally:
        marker.unlink(missing_ok=True)
        app.stop()
        httpd.shutdown()


def self_test() -> int:
    """Used by the build: does the packed app hold everything it needs?

    Run on the finished exe, because the ways a packed app breaks - a missing
    model file, a library left behind - only show up in the packed copy.
    """
    import shutil
    import tempfile

    problems: list[str] = []

    def check(name: str, work) -> None:
        try:
            if work() is False:
                problems.append(name)
        except Exception as exc:
            problems.append(f"{name}: {type(exc).__name__}: {exc}")

    def page() -> bool:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            httpd, url = serve(App(Settings(Path(tmp), MemoryStore())), 0)
            try:
                return "OtherPOV" in httpx.get(url, timeout=10).text
            finally:
                httpd.shutdown()

    def database() -> bool:
        from clipsvalorant import db

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with db.session(Path(tmp) / "t.db") as conn:
                return conn.execute("SELECT COUNT(*) FROM match").fetchone()[0] == 0

    def reader() -> bool:
        from PIL import Image, ImageDraw
        from rapidocr_onnxruntime import RapidOCR
        import numpy

        image = Image.new("RGB", (400, 100), "white")
        ImageDraw.Draw(image).text((30, 25), "ROUND WON", fill="black", font_size=48)
        found, _ = RapidOCR()(numpy.array(image))
        return bool(found) and "WON" in found[0][1].upper()

    def scores() -> bool:
        from PIL import Image, ImageDraw

        from .scoreboard import ScoreReader

        image = Image.new("RGB", (290, 48), "#555555")
        for text, x in (("7", 0.288), ("12", 0.712), ("1:24", 0.5)):
            ImageDraw.Draw(image).text((x * 290, 20), text, fill="white", font_size=16, anchor="mm")
        hud = ScoreReader().read(image)
        return hud is not None and (hud.left, hud.right) == (7, 12)

    def windows_parts() -> None:
        import keyring
        import pystray  # noqa: F401
        import webview  # noqa: F401

        if sys.platform == "win32":
            import clr  # noqa: F401
            import webview.platforms.edgechromium  # noqa: F401

            if "Win" not in type(keyring.get_keyring()).__name__ and "Chainer" not in type(keyring.get_keyring()).__name__:
                raise RuntimeError(f"wrong key store: {keyring.get_keyring()}")

    check("page", page)
    check("database", database)
    check("frame reader", reader)
    check("score reader", scores)
    check("tray image", tray_image)
    check("windows parts", windows_parts)
    for tool in ("ffmpeg", "yt-dlp"):
        check(f"{tool} is bundled", lambda tool=tool: shutil.which(tool) is not None)
    report = "\n".join(problems) or "ok"
    (home() / "self-test.txt").write_text(report, encoding="utf-8")
    if sys.stdout:
        print(report)
    return 1 if problems else 0
