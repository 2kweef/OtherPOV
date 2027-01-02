"""What the app remembers.

Ordinary settings live in a JSON file. The keys, the Twitch secret and the
server password go to the operating system's own store (Windows Credential
Manager) and are never written to that file or sent to the page.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

SERVICE = "OtherPOV"
SECRETS = ("henrik_key", "twitch_secret", "server_password")
# These belong to the window in front of you. The rest belong to whatever does
# the scanning, which may be a server.
LOCAL = ("mode", "server_url", "keep_in_tray", "notify", "check_updates", "skip_version", "auto_update", "auto_tried")
REGIONS = ("eu", "na", "ap", "kr", "latam", "br")
QUEUES = ("competitive", "unrated", "premier", "any")

DEFAULTS: dict[str, Any] = {
    "mode": "",                 # "" until set up, then "pc" or "server"
    "accounts": [],             # [{"riot_id": "Name#TAG", "region": "eu"}]
    "twitch_id": "",
    "server_url": "",
    "every_hours": 1,           # 0 turns timed scans off
    "queue": "competitive",
    "days": 14,
    "record": "often",          # keep scoreboards from live streams: often, always (half as often), off
    "older": True,              # look through saved broadcasts for matches nobody was watching
    "not_searched": [],         # accounts whose saved streams somebody stopped, in lower case
    "search_first": "",         # the account last looked at in the app
    "one_at_a_time": False,     # that search, one broadcast at once instead of four
    "light_cpu": True,
    "notify": True,
    "keep_in_tray": True,
    "check_updates": True,
    "skip_version": "",         # an update somebody said "Not now" to
    "auto_update": False,       # install them unasked, once the window is closed
    "auto_tried": "",           # the installer last run that way, so a bad one isn't run for ever
    "update_server": False,     # read by server/otherpov-update, every hour
    "last_scan": {},            # riot id (lower case) -> unix seconds
}


def home() -> Path:
    """Where everything the app writes goes."""
    override = os.environ.get("OTHERPOV_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "OtherPOV"


class KeyringStore:
    """The operating system's credential store."""

    def get(self, name: str) -> str:
        import keyring

        return keyring.get_password(SERVICE, name) or ""

    def set(self, name: str, value: str) -> None:
        import keyring

        if value:
            keyring.set_password(SERVICE, name, value)
            return
        try:
            keyring.delete_password(SERVICE, name)
        except keyring.errors.PasswordDeleteError:
            pass  # it was not there, which is what was asked for


class MemoryStore:
    """For tests, and for looking at the app without touching real keys."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, name: str) -> str:
        return self._data.get(name, "")

    def set(self, name: str, value: str) -> None:
        self._data[name] = value


def clean_account(raw: Any) -> dict[str, str]:
    """One account from the page, checked. Raises ValueError with a sentence."""
    raw = raw if isinstance(raw, dict) else {}
    name, _, tag = str(raw.get("riot_id") or "").partition("#")
    name, tag = name.strip(), tag.strip().lstrip("#")
    if not name or not tag or len(name) > 32 or len(tag) > 12:
        raise ValueError("Enter your full Riot ID, with the # and tag. For example Name#EUW.")
    region = str(raw.get("region") or "eu").lower()
    if region not in REGIONS:
        raise ValueError("Pick a region from the list.")
    return {"riot_id": f"{name}#{tag}", "region": region}


def clean_url(raw: str) -> str:
    """A server address as somebody would type it, made into a base URL."""
    from urllib.parse import urlsplit

    text = (raw or "").strip().rstrip("/")
    if not text:
        raise ValueError("Enter your server's address. For example 192.168.1.50:8765.")
    if "://" not in text:
        text = "http://" + text
    parts = urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("That port isn't a valid number.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("That doesn't look like a server address. Try 192.168.1.50:8765.")
    if parts.username or parts.password:
        raise ValueError("Put the password in its own box, not in the address.")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


class Settings:
    def __init__(self, folder: Path | None = None, secrets: Any = None) -> None:
        self.folder = folder or home()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "settings.json"
        self.secrets = secrets if secrets is not None else KeyringStore()
        self._lock = threading.RLock()
        self._data = json.loads(json.dumps(DEFAULTS))
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        if isinstance(stored, dict):
            self._data.update({k: v for k, v in stored.items() if k in DEFAULTS})
        if self._data["record"] not in ("often", "always", "off"):
            self._data["record"] = "always"     # an older version had a fourth choice

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            return self._data[key]

    def update(self, **changes: Any) -> None:
        with self._lock:
            for key, value in changes.items():
                if key not in DEFAULTS:
                    raise KeyError(key)
                self._data[key] = value
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    def mark_scanned(self, riot_id: str, when: float) -> None:
        with self._lock:
            self.update(last_scan={**self._data["last_scan"], riot_id.lower(): int(when)})

    @property
    def ready(self) -> bool:
        """Whether there is enough here to start."""
        if self["mode"] == "server":
            return bool(self["server_url"])
        if self["mode"] == "pc":
            return bool(self["accounts"] and self.secrets.get("henrik_key"))
        return False

    def public(self) -> dict[str, Any]:
        """What the page may see: every setting, and which secrets exist."""
        with self._lock:
            out = {k: v for k, v in self._data.items() if k != "last_scan"}
        out["saved"] = {name: bool(self.secrets.get(name)) for name in SECRETS}
        out["ready"] = self.ready
        return out

    # -- changes that arrive from the page, checked one by one

    def apply(self, body: dict[str, Any]) -> None:
        changes: dict[str, Any] = {}
        if "mode" in body:
            if body["mode"] not in ("pc", "server"):
                raise ValueError("Pick this PC or a server.")
            changes["mode"] = body["mode"]
        if "accounts" in body:
            seen: dict[str, dict[str, str]] = {}
            for raw in list(body["accounts"] or [])[:20]:
                acct = clean_account(raw)
                seen.setdefault(acct["riot_id"].lower(), acct)
            changes["accounts"] = list(seen.values())
        if "twitch_id" in body:
            changes["twitch_id"] = str(body["twitch_id"] or "").strip()
        if "server_url" in body:
            changes["server_url"] = clean_url(str(body["server_url"] or ""))
        if "every_hours" in body:
            hours = int(body["every_hours"])
            if hours not in (0, 1, 3, 6, 12, 24):
                raise ValueError("Pick how often to scan from the list.")
            changes["every_hours"] = hours
        if "queue" in body:
            if body["queue"] not in QUEUES:
                raise ValueError("Pick a queue from the list.")
            changes["queue"] = body["queue"]
        if "record" in body:
            if body["record"] not in ("often", "always", "off"):
                raise ValueError("Pick when to save scoreboards from the list.")
            changes["record"] = body["record"]
        if "days" in body:
            changes["days"] = max(1, min(30, int(body["days"])))
        for flag in ("older", "one_at_a_time", "light_cpu", "notify", "keep_in_tray", "check_updates", "auto_update", "update_server"):
            if flag in body:
                changes[flag] = bool(body[flag])
        if "not_searched" in body:
            changes["not_searched"] = sorted({str(x).lower()[:40] for x in list(body["not_searched"] or [])[:50]})
        if "search_first" in body:
            changes["search_first"] = str(body["search_first"] or "").lower()[:40]
        if "skip_version" in body:
            changes["skip_version"] = str(body["skip_version"] or "")[:20]
        for name in SECRETS:
            value = str(body.get(name) or "").strip()
            if value:  # an empty box means "keep the one I saved"
                self.secrets.set(name, value)
        self.update(**changes)
