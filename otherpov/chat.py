"""What chat said during a saved broadcast.

Twitch has no public way to ask for this. It is what its own video page asks,
without logging in, and could change or stop without notice, so everything
that uses it carries on when it does.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from typing import Any

import httpx

log = logging.getLogger(__name__)

URL = "https://gql.twitch.tv/gql"
CLIENT = "kimne78kx3ncx6brgo4mv6wki5h1ko"       # the video page's own, and public
QUERY = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"
PIECE_S = 60
MOST_PAGES = 30             # to a minute, which is a very busy chat
MOST_S = 360                # in one go: the longest clip and some
KEPT = 240
NOT_NOW = "Twitch isn't giving out old chat at the moment."
COLOUR = re.compile(r"^#[0-9A-Fa-f]{6}$")
EMOTE = re.compile(r"^[A-Za-z0-9_]{1,80}$")


class NoChat(RuntimeError):
    """Said to the person as it is."""


def tidy(node: dict[str, Any]) -> dict[str, Any] | None:
    """One message, down to what is shown."""
    message, who = node.get("message") or {}, node.get("commenter") or {}
    parts = []
    for bit in message.get("fragments") or []:
        text, emote = str(bit.get("text") or "")[:500], str((bit.get("emote") or {}).get("emoteID") or "")
        if text:
            parts.append({"text": text, "emote": emote} if EMOTE.match(emote) else {"text": text})
    if not parts:
        return None
    colour = str(message.get("userColor") or "")
    return {"at": max(0, int(node.get("contentOffsetSeconds") or 0)), "parts": parts,
            "name": str(who.get("displayName") or "Deleted account")[:40], "colour": colour if COLOUR.match(colour) else ""}


class Chat:
    """Messages by the minute, each minute asked for once."""

    def __init__(self, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client(timeout=15)
        self._kept: OrderedDict[tuple[str, int], list[dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()
        self._rest = 0.0                # after a refusal, when to ask again

    def between(self, vod: str, start: float, end: float) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[0-9]{6,14}", str(vod)):
            raise ValueError("That isn't a Twitch video.")
        if not (abs(start) < 1e6 and abs(end) < 1e6):
            raise ValueError("Pick a start and an end.")
        start, end = max(0, int(start)), int(end)
        if not 0 < end - start <= MOST_S:
            raise ValueError("That's too much chat in one go.")
        out = []
        for n in range(start // PIECE_S, (end - 1) // PIECE_S + 1):
            out += [m for m in self._minute(str(vod), n) if start <= m["at"] < end]
        return out

    def _minute(self, vod: str, n: int) -> list[dict[str, Any]]:
        with self._lock:                # one question at a time
            if (vod, n) in self._kept:
                self._kept.move_to_end((vod, n))
                return self._kept[vod, n]
            if time.monotonic() < self._rest:
                raise NoChat(NOT_NOW)
            got = self._fetch(vod, n * PIECE_S, (n + 1) * PIECE_S)
            self._kept[vod, n] = got
            while len(self._kept) > KEPT:
                self._kept.popitem(last=False)
            return got

    def _fetch(self, vod: str, start: int, end: int) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out, at = [], start
        for _ in range(MOST_PAGES):
            edges, more = self._page(vod, at)
            last = at
            for edge in edges:
                node = edge.get("node") or {}
                last = max(last, int(node.get("contentOffsetSeconds") or 0))
                if node.get("id") in seen:
                    continue
                seen.add(node.get("id"))
                message = tidy(node)
                if message and start <= message["at"] < end:
                    out.append(message)
            if not edges or not more or last >= end:
                break
            at = last if last > at else at + 1      # a second busier than a page
        return sorted(out, key=lambda m: m["at"])

    def _page(self, vod: str, at: int) -> tuple[list[dict[str, Any]], bool]:
        try:
            resp = self._http.post(URL, headers={"Client-ID": CLIENT}, json={
                "operationName": "VideoCommentsByOffsetOrCursor",
                "variables": {"videoID": vod, "contentOffsetSeconds": at},
                "extensions": {"persistedQuery": {"version": 1, "sha256Hash": QUERY}}})
            resp.raise_for_status()
            got = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            self._refused(type(exc).__name__)
        if isinstance(got, list):
            got = got[0] if got else {}
        if got.get("errors"):
            self._refused(str((got["errors"][0] or {}).get("message"))[:120])
        video = (got.get("data") or {}).get("video")
        if video is None:
            raise NoChat("This stream has gone from Twitch, and its chat with it.")
        comments = video.get("comments") or {}
        return comments.get("edges") or [], bool((comments.get("pageInfo") or {}).get("hasNextPage"))

    def _refused(self, why: str) -> None:
        log.warning("chat: Twitch wouldn't answer: %s", why)
        self._rest = time.monotonic() + 30
        raise NoChat(NOT_NOW)
