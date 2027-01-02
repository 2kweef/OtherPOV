"""Clips kept by whatever does the scanning, to watch from any device.

A folder of files. Each clip is an mp4, a picture, a few facts as json, and
its chat if there was any, all named by an id nobody could guess.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from clipsvalorant import vod as vods

log = logging.getLogger(__name__)

ROOM = 5 * 1024 ** 3
SPARE = 1024 ** 3               # left free on the disk, whatever ROOM says
ID = re.compile(r"^[0-9a-f]{32}$")
ABOUT = ("channel", "map", "label", "score", "kind")


class Gone(LookupError):
    """Asked for a clip that isn't there."""


def look(path: Path) -> dict[str, Any]:
    """Length, size of picture, frames a second, and whether there's sound.

    Read from ffmpeg itself: the Windows app has no ffprobe.
    """
    said = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path)], capture_output=True, text=True,
                          errors="replace", timeout=60, creationflags=vods._QUIET).stderr
    long = re.search(r"Duration: (\d+):(\d+):([\d.]+)", said)
    video = re.search(r"Stream #.*Video:.*?[ ,](\d{2,5})x(\d{2,5})[ ,]", said)
    fps = re.search(r"Stream #.*Video:.* ([\d.]+) fps", said)
    if not long or not video:
        raise ValueError("That video can't be read.")
    return {"length": int(long[1]) * 3600 + int(long[2]) * 60 + float(long[3]),
            "width": int(video[1]), "height": int(video[2]), "fps": float(fps[1]) if fps else 30.0,
            "sound": bool(re.search(r"Stream #.*Audio:", said))}


class Library:
    def __init__(self, folder: Path, room: int = ROOM) -> None:
        self.folder, self.room = folder, room
        self._lock = threading.RLock()
        self._clips: dict[str, dict[str, Any]] = {}
        for file in folder.glob("*.json") if folder.exists() else ():
            if ID.match(file.stem) and file.with_suffix(".mp4").exists():
                try:
                    self._clips[file.stem] = {**json.loads(file.read_text(encoding="utf-8")), "id": file.stem}
                except (OSError, ValueError):
                    log.warning("a saved clip's details can't be read: %s", file.stem)

    # -- looking

    def used(self) -> int:
        with self._lock:
            return sum(c["size"] for c in self._clips.values())

    def public(self) -> dict[str, Any]:
        with self._lock:
            clips = sorted(self._clips.values(), key=lambda c: -c["made"])
            return {"clips": clips, "used": self.used(), "room": self.room, "faces": self.faces()}

    def get(self, clip_id: str) -> dict[str, Any]:
        with self._lock:
            if not ID.match(str(clip_id)) or clip_id not in self._clips:
                raise Gone("That clip has been deleted.")
            return dict(self._clips[clip_id])

    def path(self, clip_id: str, kind: str = "mp4") -> Path:
        self.get(clip_id)
        return self.folder / f"{clip_id}.{kind}"

    def chat(self, clip_id: str) -> list[dict[str, Any]]:
        try:
            return json.loads(self.path(clip_id, "chat").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    # -- changing

    def check_room(self, more: int = 0) -> None:
        if self.used() + more > self.room:
            raise ValueError(f"Saved clips are using all {self.room / 1024 ** 3:.0f} GB they're allowed. Delete some first, or save to this device.")
        self.folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.folder).free - more < SPARE:
            raise ValueError("The disk clips are saved on is nearly full. Delete some first, or save to this device.")

    def add(self, file: Path, name: str, about: dict[str, Any], chat: list[dict[str, Any]] | None = None) -> str:
        """Take a finished file in. It's moved, not copied."""
        facts, size = look(file), file.stat().st_size
        with self._lock:
            self.check_room(size)
            clip_id = secrets.token_hex(16)
            clip = {"id": clip_id, "name": name, "made": int(time.time()), "size": size, **facts,
                    **{k: str(about.get(k) or "")[:80] for k in ABOUT},
                    "started": int(about.get("started") or 0), "chat": bool(chat)}
            at = min(1.0, facts["length"] / 2)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", "-y", "-ss", f"{at:.2f}", "-i", str(file), "-frames:v", "1",
                            "-vf", "scale=480:-2", str(self.folder / f"{clip_id}.jpg")],
                           capture_output=True, timeout=60, creationflags=vods._QUIET)
            if chat:
                (self.folder / f"{clip_id}.chat").write_text(json.dumps(chat), encoding="utf-8")
            shutil.move(file, self.folder / f"{clip_id}.mp4")
            self._write(clip)
            return clip_id

    def _write(self, clip: dict[str, Any]) -> None:
        part = self.folder / f"{clip['id']}.part"
        part.write_text(json.dumps(clip), encoding="utf-8")
        part.replace(self.folder / f"{clip['id']}.json")
        self._clips[clip["id"]] = clip

    def rename(self, clip_id: str, name: str) -> None:
        with self._lock:
            self._write({**self.get(clip_id), "name": name})

    def delete(self, clip_id: str) -> None:
        with self._lock:
            self.get(clip_id)
            # The film first: if Windows has it open this fails, and nothing is half gone.
            try:
                (self.folder / f"{clip_id}.mp4").unlink(missing_ok=True)
            except PermissionError:
                raise ValueError("That clip is being played. Stop it, then delete it.") from None
            for kind in ("json", "jpg", "chat"):
                (self.folder / f"{clip_id}.{kind}").unlink(missing_ok=True)
            del self._clips[clip_id]

    # -- where each streamer's camera is

    def faces(self) -> dict[str, list[float] | None]:
        try:
            got = json.loads((self.folder / "faces").read_text(encoding="utf-8"))
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def remember_face(self, channel: str, box: list[float] | None) -> None:
        if channel:
            with self._lock:
                (self.folder / "faces").write_text(json.dumps({**self.faces(), channel.lower(): box}), encoding="utf-8")
