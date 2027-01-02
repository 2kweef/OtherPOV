"""Reading the strip across the top of Valorant: two scores and the clock.

Streamers use different resolutions and overlays, but the strip only ever
moves in two ways: the scores sit nearer or further from the middle when the
game is stretched, and the whole thing sits a little lower under a frame. So
instead of searching a picture for text, which takes over a second, this looks
straight at the few places a score can be.

Checked on 30 December 2026 against 17 live previews at the size kept here: 11
of the 13 with a scoreboard were read correctly, two were missed, none were
read wrongly, and nothing was read off the four showing menus or a browser.
"""

from __future__ import annotations

import io
import re
import threading
from dataclasses import dataclass
from typing import Any

# The part of the screen kept, as fractions of its width and height. Nothing
# outside it is ever stored: a webcam, a chat or somebody's desktop is not
# ours to keep.
LEFT, RIGHT, BOTTOM = 0.33, 0.67, 0.10

ROWS = (0.42, 0.66)                 # down the strip: usual, and under a frame
SPREADS = (0.212, 0.25, 0.28)       # out from the middle: 16:9, 16:10, 4:3
SURE = 0.6
MOST = 40                           # rounds one team can plausibly have won
CLOCK = re.compile(r"^([01])[:.;]?([0-5]\d)$")


@dataclass(frozen=True)
class Hud:
    left: int                       # the streamer's own team is always on the left
    right: int
    clock: int | None = None        # seconds left, when a clock was showing
    place: tuple[float, float] = (ROWS[0], SPREADS[0])


def strip(image: Any) -> Any:
    """Just the scoreboard, cut from a whole frame."""
    w, h = image.size
    return image.convert("RGB").crop((round(w * LEFT), 0, round(w * RIGHT), round(h * BOTTOM)))


def pack(image: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=80)
    return out.getvalue()


def unpack(blob: bytes) -> Any:
    from PIL import Image

    return Image.open(io.BytesIO(blob)).convert("RGB")


class ScoreReader:
    """One text recogniser. Not shared between threads; make one for each."""

    def __init__(self, threads: int = 1) -> None:
        from rapidocr_onnxruntime import RapidOCR

        from clipsvalorant.vision import ENGINE, _threads_capped

        with _threads_capped(threads):
            self._engine = RapidOCR(**ENGINE)
        self._lock = threading.Lock()

    def _text(self, image: Any, cx: float, cy: float, w: float, h: float) -> tuple[str, float]:
        import numpy
        from PIL import Image

        W, H = image.size
        box = (max(0, int((cx - w / 2) * W)), max(0, int((cy - h / 2) * H)),
               min(W, int((cx + w / 2) * W)), min(H, int((cy + h / 2) * H)))
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            return "", 0.0
        cut = image.crop(box)
        cut = cut.resize((max(8, int(cut.width * 48 / cut.height)), 48), Image.LANCZOS)
        with self._lock:
            found, _ = self._engine(numpy.asarray(cut)[:, :, ::-1],
                                    use_det=False, use_cls=False, use_rec=True)
        if not found:
            return "", 0.0
        return str(found[0][0]).strip(), float(found[0][1])

    def _score(self, image: Any, cx: float, cy: float) -> int | None:
        text, sure = self._text(image, cx, cy, 0.065, 0.36)
        if sure < SURE or not (text.isascii() and text.isdigit()) or len(text) > 2:
            return None
        return int(text) if int(text) <= MOST else None

    def read(self, image: Any, hint: tuple[float, float] | None = None) -> Hud | None:
        """The scores in a strip, or None if there is no scoreboard in it."""
        places = [(row, spread) for row in ROWS for spread in SPREADS]
        if hint in places:
            places.remove(hint)
            places.insert(0, hint)
        for row, spread in places:
            left = self._score(image, 0.5 - spread, row)
            if left is None:
                continue
            right = self._score(image, 0.5 + spread, row)
            if right is None:
                continue
            text, sure = self._text(image, 0.5, row - 0.01, 0.16, 0.40)
            m = CLOCK.match(text) if sure >= SURE else None
            return Hud(left, right, int(m[1]) * 60 + int(m[2]) if m else None, (row, spread))
        return None
