"""Cutting a stretch of a broadcast into an mp4, and making new ones from those.

Only the pieces of the stream that hold the clip are fetched, and they are
copied rather than re-encoded: quick, and exactly the quality it was streamed
in. The price is that a cut can only begin where the video has a whole
picture, so a clip may start up to a couple of seconds early.

Tall versions and montages do have to be encoded again, which takes about as
long as they run for.
"""

from __future__ import annotations

import logging
import re
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from clipsvalorant import vod as vods

from .chat import Chat, NoChat
from .library import Library

log = logging.getLogger(__name__)

SHORTEST_S, LONGEST_S = 3, 300
KEEP_S = 2 * 3600                   # made to be taken away, not kept here
KEEP = 12
WAITING = 5
TIMEOUT_S = 600
ENCODE_TIMEOUT_S = 2 * 3600
MONTAGE, MONTAGE_S = 20, 900
TALL = (1080, 1920)
COPY = ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-avoid_negative_ts", "make_zero"]
VOD = re.compile(r"^[0-9]{6,14}$")
# The best that phones, browsers and editors all play.
FORMAT = "b[vcodec^=avc1][height<=1080]/b[height<=1080]/b[vcodec^=avc1]/b/bv*"


def clean_name(raw: str) -> str:
    """A file name any system accepts."""
    name = re.sub(r"[^\w .()#&+'-]", "", str(raw or ""), flags=re.UNICODE)
    name = re.sub(r"\s+", " ", name).strip(" .")[:120].strip(" .")
    return name or "OtherPOV clip"


def playlist_for(index: vods.Index, start: float, end: float) -> tuple[str, float]:
    """The pieces between two times, and how far into the first one to begin."""
    first = index.covering(start)
    if first is None:
        raise ValueError("That moment isn't in the stream.")
    i, into = first
    last = index.covering(min(end, index.total - 0.01))
    j = last[0] if last else i
    longest = max(index.durations[i:j + 1])
    lines = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{int(longest) + 1}",
             "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-MEDIA-SEQUENCE:0"]
    if index.init:
        lines.append(f'#EXT-X-MAP:URI="{index.init}"')
    for k in range(i, j + 1):
        # Where Twitch has silenced music it lists the original, which it then
        # refuses to send, beside a silenced copy that it will.
        lines += [f"#EXTINF:{index.durations[k]:.3f},", index.urls[k].replace("-unmuted.", "-muted.")]
    return "\n".join([*lines, "#EXT-X-ENDLIST"]) + "\n", into


class _Source(vods.FrameReader):
    def _resolve(self, vod_id: str) -> str | None:
        try:
            done = subprocess.run(
                ["yt-dlp", "-g", "--no-warnings", "-f", FORMAT, f"https://www.twitch.tv/videos/{vod_id}"],
                capture_output=True, text=True, timeout=90, creationflags=vods._QUIET)
        except (OSError, subprocess.SubprocessError):
            return None
        return next((x.strip() for x in done.stdout.splitlines() if x.startswith("http")), None)


@cache
def encoder() -> tuple[str, ...]:
    """The H.264 encoder this ffmpeg has. The Windows app's comes without x264."""
    try:
        have = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True,
                              timeout=30, creationflags=vods._QUIET).stdout
    except (OSError, subprocess.SubprocessError):
        have = ""
    if " libx264 " in have or " libopenh264 " not in have:
        return ("-c:v", "libx264", "-preset", "veryfast", "-crf", "20")
    return ("-c:v", "libopenh264", "-b:v", "10M", "-maxrate", "14M", "-allow_skip_frames", "0")


def clean_box(raw: Any) -> list[float] | None:
    """A rectangle over the picture, in fractions of it. None is no camera."""
    if raw is None:
        return None
    try:
        x, y, w, h = (float(v) for v in raw)
    except (TypeError, ValueError):
        raise ValueError("Draw a box around the camera.") from None
    if not (0 <= x < 1 and 0 <= y < 1 and 0.03 <= w <= 1 and 0.03 <= h <= 1):
        raise ValueError("Draw a bigger box around the camera.")
    return [round(v, 4) for v in (x, y, min(w, 1 - x), min(h, 1 - y))]


def tall_filter(width: int, height: int, box: list[float] | None) -> str:
    """The camera across the top and the middle of the game under it."""
    wide, high = TALL

    def fill(w: int, h: int) -> str:
        return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=bicubic,crop={w}:{h},setsar=1"
    if box is None:
        return f"[0:v]{fill(wide, high)},format=yuv420p[v]"
    even = lambda v: max(2, int(v) // 2 * 2)        # noqa: E731
    x, y, w, h = int(box[0] * width) // 2 * 2, int(box[1] * height) // 2 * 2, even(box[2] * width), even(box[3] * height)
    top = even(min(860, max(480, wide * h / w)))
    return (f"[0:v]split[a][b];[a]crop={w}:{h}:{x}:{y},{fill(wide, top)}[cam];"
            f"[b]{fill(wide, high - top)}[game];[cam][game]vstack,format=yuv420p[v]")


class Clips:
    """One at a time, oldest first. Each is handed to the library, or kept until it's fetched."""

    def __init__(self, folder: Path, library: Library | None = None, chat: Chat | None = None,
                 threads: Callable[[], int] = lambda: 2, left: Any = ()) -> None:
        self.folder = folder
        self.library = library or Library(folder.with_name("saved"))
        self._chat, self._threads = chat or Chat(), threads
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._turn = threading.Lock()
        # From before a restart: ones ready to collect, and ones to make again.
        for job in left:
            if job.get("state") == "done" and (job.get("keep") or (folder / f"{job['id']}.mp4").exists()):
                self._jobs[job["id"]] = job
        for old in folder.glob("*.*") if folder.exists() else ():
            if old.name.removesuffix(".mp4") not in self._jobs:
                old.unlink(missing_ok=True)
        for job in left:
            if job["id"] not in self._jobs and job.get("state") != "failed":
                try:
                    {"clip": self.ask, "vertical": self.vertical, "montage": self.montage}[job["how"][0]](*job["how"][1:], ticket=job["id"])
                except (ValueError, LookupError, TypeError) as exc:
                    self._jobs[job["id"]] = {**job, "state": "failed", "text": str(exc)}

    def remember(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(j) for j in self._jobs.values()]

    def _add(self, name: str, keep: bool, work: Callable[[dict[str, Any], Path], tuple[dict[str, Any], list]],
             how: list[Any], ticket: str) -> dict[str, Any]:
        if keep:
            self.library.check_room()
        with self._lock:
            self._tidy()
            if sum(j["state"] in ("waiting", "running") for j in self._jobs.values()) >= WAITING:
                raise ValueError("A few clips are being made already. Wait for one to finish.")
            job = {"id": ticket or secrets.token_hex(16), "state": "waiting", "percent": 0, "text": "Waiting", "keep": keep,
                   "name": clean_name(name) + ".mp4", "made": time.time(), "size": 0, "clip": "", "how": how}
            self._jobs[job["id"]] = job
        threading.Thread(target=self._run, args=(job, work), daemon=True, name="clip").start()
        return self.get(job["id"])

    def ask(self, vod: str, start: float, end: float, name: str, keep: bool = False,
            about: dict[str, Any] | None = None, *, ticket: str = "") -> dict[str, Any]:
        if not VOD.match(str(vod)):
            raise ValueError("That isn't a Twitch video.")
        start, end = float(start), float(end)
        if not (abs(start) < 1e6 and abs(end) < 1e6):       # also turns away "nan"
            raise ValueError("Pick a start and an end.")
        start = max(0.0, start)
        if end - start < SHORTEST_S:
            raise ValueError(f"A clip has to be at least {SHORTEST_S} seconds long.")
        if end - start > LONGEST_S:
            raise ValueError(f"A clip can be up to {LONGEST_S // 60} minutes long.")
        return self._add(name, keep, lambda job, part: self._cut(job, part, str(vod), start, end, about or {}),
                         ["clip", str(vod), start, end, name, keep, about or {}], ticket)

    def vertical(self, clip_id: str, box: Any, keep: bool = True, *, ticket: str = "") -> dict[str, Any]:
        """A tall version of a saved clip, for phones."""
        clip, box = self.library.get(clip_id), clean_box(box)
        if clip["height"] > clip["width"]:
            raise ValueError("That clip is vertical already.")
        self.library.remember_face(clip["channel"], box)
        return self._add(f"{clip['name'].removesuffix('.mp4')} vertical", keep, lambda job, part: self._tall(job, part, clip, box),
                         ["vertical", clip_id, box, keep], ticket)

    def montage(self, clip_ids: Any, name: str, keep: bool = True, *, ticket: str = "") -> dict[str, Any]:
        """Saved clips one after another, in the order given."""
        if not isinstance(clip_ids, list) or not 2 <= len(clip_ids) <= MONTAGE:
            raise ValueError(f"Pick between 2 and {MONTAGE} clips.")
        clips = [self.library.get(str(c)) for c in clip_ids]
        if sum(c["length"] for c in clips) > MONTAGE_S:
            raise ValueError(f"A montage can be up to {MONTAGE_S // 60} minutes long.")
        return self._add(name or "Montage", keep, lambda job, part: self._join(job, part, clips),
                         ["montage", clip_ids, name, keep], ticket)

    @property
    def busy(self) -> bool:
        with self._lock:
            return any(j["state"] in ("waiting", "running") for j in self._jobs.values())

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return {k: v for k, v in job.items() if k != "how"} if job else None

    def file(self, job_id: str) -> tuple[Path, str] | None:
        job = self.get(job_id)
        path = self.folder / f"{job_id}.mp4"
        return (path, job["name"]) if job and job["state"] == "done" and path.exists() else None

    def _tidy(self) -> None:
        done = sorted((j for j in self._jobs.values() if j["state"] in ("done", "failed")), key=lambda j: -j["made"])
        for n, job in enumerate(done):
            if n >= KEEP or time.time() - job["made"] > KEEP_S:
                (self.folder / f"{job['id']}.mp4").unlink(missing_ok=True)
                self._jobs.pop(job["id"], None)

    def _run(self, job: dict[str, Any], work: Callable[[dict[str, Any], Path], tuple[dict[str, Any], list]]) -> None:
        with self._turn:
            part = self.folder / f"{job['id']}.part.mp4"
            job["state"] = "running"
            began = time.time()
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                about, chat = work(job, part)
                size = part.stat().st_size
                if job["keep"]:
                    job["text"] = "Saving it"
                    job["clip"] = self.library.add(part, job["name"], about, chat)
                else:
                    part.replace(self.folder / f"{job['id']}.mp4")
                log.info("%s: %d MB in %d s", about.get("kind") or "clip", size // 1048576, time.time() - began)
                job.update(state="done", percent=100, text="Ready", made=time.time(), size=size)
            except (ValueError, LookupError) as exc:
                log.info("a clip wasn't made: %s", exc)
                job.update(state="failed", text=str(exc))
            except Exception:
                log.exception("making a clip failed")
                job.update(state="failed", text="Couldn't make this clip. Try again.")
            finally:
                for left in self.folder.glob(f"{job['id']}.*"):
                    if left.name != f"{job['id']}.mp4":
                        try:
                            left.unlink(missing_ok=True)
                        except OSError:
                            pass

    def _cut(self, job: dict[str, Any], part: Path, vod: str, start: float, end: float, about: dict[str, Any]) -> tuple[dict[str, Any], list]:
        job["text"] = "Opening the stream"
        whole, spec = self.folder / f"{job['id']}.whole.mp4", self.folder / f"{job['id']}.m3u8"
        index = _Source(self.folder).index(vod)
        if index is None:
            raise ValueError("Twitch won't open this stream. It may be deleted or for subscribers only.")
        text, into = playlist_for(index, start, end)
        spec.write_text(text, encoding="utf-8")
        length = min(end, index.total) - start
        job["text"] = "Downloading the clip"
        # Two steps, both copies. Asked to start partway through a playlist,
        # ffmpeg goes back to the start of a ten second piece; in a file it
        # goes to the nearest whole picture.
        self._ffmpeg(job, [*vods.LOCAL_HLS_ARGS, "-i", str(spec)], COPY, whole, into + length)
        job["text"] = "Trimming it"
        self._ffmpeg(job, ["-ss", f"{into:.3f}", "-i", str(whole)],
                     [*COPY, "-t", f"{length:.3f}", "-movflags", "+faststart"], part, None)
        said: list[dict[str, Any]] = []
        if job["keep"]:
            job["text"] = "Getting the chat"
            try:
                said = [{**m, "at": m["at"] - int(start)} for m in self._chat.between(vod, start, start + length + 1)]
            except (NoChat, ValueError) as exc:         # a clip without it is still a clip
                log.info("no chat for this clip: %s", exc)
        return {**about, "kind": "clip"}, said

    def _encode(self, *sound: str) -> list[str]:
        return [*encoder(), "-threads", str(self._threads()), "-pix_fmt", "yuv420p", *sound]

    def _tall(self, job: dict[str, Any], part: Path, clip: dict[str, Any], box: list[float] | None) -> tuple[dict[str, Any], list]:
        job["text"] = "Making the vertical version"
        self._ffmpeg(job, ["-i", str(self.library.path(clip["id"]))],
                     ["-filter_complex", tall_filter(clip["width"], clip["height"], box), "-map", "[v]", "-map", "0:a:0?",
                      *self._encode("-c:a", "aac", "-b:a", "160k"), "-movflags", "+faststart"], part, clip["length"], ENCODE_TIMEOUT_S)
        return {**clip, "kind": "vertical"}, []

    def _join(self, job: dict[str, Any], part: Path, clips: list[dict[str, Any]]) -> tuple[dict[str, Any], list]:
        """Each made the same shape on its own, then all put together untouched."""
        tall = all(c["height"] > c["width"] for c in clips)
        short = min(1080, max(min(c["width"], c["height"]) for c in clips)) // 2 * 2
        long = short * 16 // 9 // 2 * 2
        wide, high = (short, long) if tall else (long, short)
        fps = 60 if max(c["fps"] for c in clips) > 31 else 30
        total, done, parts = sum(c["length"] for c in clips), 0.0, []
        for n, clip in enumerate(clips, 1):
            job["text"] = f"Adding clip {n} of {len(clips)}"
            piece = self.folder / f"{job['id']}.{n}.mkv"
            silence = [] if clip["sound"] else ["-f", "lavfi", "-t", f"{clip['length']:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
            self._ffmpeg(job, ["-i", str(self.library.path(clip["id"])), *silence],
                         ["-map", "0:v:0", "-map", "0:a:0" if clip["sound"] else "1:a:0",
                          "-vf", f"scale={wide}:{high}:force_original_aspect_ratio=decrease,pad={wide}:{high}:-1:-1,setsar=1,fps={fps}", "-af", "apad",
                          *self._encode("-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"), "-shortest"],
                         piece, total, ENCODE_TIMEOUT_S, already=done)
            done += clip["length"]
            parts.append(piece)
        job["text"] = "Putting it together"
        order = self.folder / f"{job['id']}.txt"
        order.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
        self._ffmpeg(job, ["-f", "concat", "-safe", "1", "-i", str(order)],
                     ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"], part, None)
        return {"kind": "montage", "label": f"{len(clips)} clips"}, []

    @staticmethod
    def _ffmpeg(job: dict[str, Any], source: list[str], how: list[str], dest: Path, length: float | None,
                timeout: float = TIMEOUT_S, already: float = 0.0) -> None:
        """Run it. With a length, its progress is reported."""
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-y", *source, *how, str(dest)]
        run = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               stdin=subprocess.DEVNULL, creationflags=vods._QUIET)
        said: list[str] = []
        listen = threading.Thread(target=lambda: said.extend(run.stderr), daemon=True)
        listen.start()
        stop = threading.Timer(timeout, run.kill)
        stop.start()
        try:
            for line in run.stdout:
                key, _, value = line.strip().partition("=")
                if length and key == "out_time_us" and value.lstrip("-").isdigit():
                    job["percent"] = max(job["percent"], min(99, int((already + int(value) / 1e6) * 100 / length)))
            run.wait()
        finally:
            stop.cancel()
        listen.join(2)
        if run.returncode or not dest.exists() or dest.stat().st_size < 1_000:
            log.warning("ffmpeg couldn't make a clip: %s", " ".join(said)[-300:])
            raise ValueError("Twitch wouldn't send that part of the stream. Try again." if "copy" in how and "concat" not in source
                             else "Couldn't make that video. Try again.")
