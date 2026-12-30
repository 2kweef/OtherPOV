"""Downloads ffmpeg and yt-dlp for Windows into bin/, checking each against
the checksum its own project publishes. Nothing is kept if one doesn't match."""

from __future__ import annotations

import hashlib
import io
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
FFMPEG = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
YTDLP = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as resp:
        return resp.read()


def sums(text: str) -> dict[str, str]:
    return {name.lstrip("*"): digest.lower() for digest, name in
            (line.split(None, 1) for line in text.splitlines() if len(line.split(None, 1)) == 2)}


def checked(base: str, name: str, known: dict[str, str]) -> bytes:
    print(f"Downloading {name}...")
    data = get(base + name)
    if hashlib.sha256(data).hexdigest() != known[name]:
        sys.exit(f"{name} does not match its published checksum. Nothing was installed.")
    return data


def main() -> None:
    BIN.mkdir(exist_ok=True)
    known = sums(get(FFMPEG + "checksums.sha256").decode())
    builds = [(tuple(map(int, m[1].split("."))), n) for n in known
              if (m := re.fullmatch(r"ffmpeg-n([\d.]+)-latest-win64-lgpl-[\d.]+\.zip", n))]
    archive = zipfile.ZipFile(io.BytesIO(checked(FFMPEG, max(builds)[1], known)))
    for entry in archive.namelist():
        if entry.endswith("/bin/ffmpeg.exe"):
            (BIN / "ffmpeg.exe").write_bytes(archive.read(entry))
        elif entry.count("/") == 1 and entry.endswith("LICENSE.txt"):
            (BIN / "ffmpeg-LICENSE.txt").write_bytes(archive.read(entry))
    known = sums(get(YTDLP + "SHA2-256SUMS").decode())
    (BIN / "yt-dlp.exe").write_bytes(checked(YTDLP, "yt-dlp.exe", known))
    for name in ("ffmpeg.exe", "yt-dlp.exe"):
        if not (BIN / name).exists():
            sys.exit(f"{name} was not in the download.")
    print("Done.")


if __name__ == "__main__":
    main()
