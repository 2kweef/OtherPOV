"""Trying the keys out before anything depends on them."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

HENRIK = "https://api.henrikdev.xyz"
TWITCH = "https://id.twitch.tv/oauth2/token"
TIMEOUT = 20


def henrik(key: str, riot_id: str) -> dict[str, Any]:
    """Is this key accepted, and does this Riot ID exist?"""
    if not key:
        return {"ok": False, "field": "henrik_key", "message": "Paste your HenrikDev key."}
    name, _, tag = riot_id.partition("#")
    try:
        resp = httpx.get(
            f"{HENRIK}/valorant/v1/account/{quote(name, safe='')}/{quote(tag, safe='')}",
            headers={"Authorization": key}, timeout=TIMEOUT,
        )
    except httpx.InvalidURL:
        return {"ok": False, "field": "riot_id", "message": "That Riot ID can't be looked up."}
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "field": "henrik_key",
                "message": "Couldn't reach HenrikDev. Check your connection and try again."}
    if resp.status_code in (401, 403):
        return {"ok": False, "field": "henrik_key",
                "message": "HenrikDev rejected this key. Copy it again from their dashboard."}
    if resp.status_code == 404:
        return {"ok": False, "field": "riot_id",
                "message": f"No Valorant account called {riot_id}. Check the name and tag."}
    if resp.status_code == 429:
        return {"ok": False, "field": "henrik_key",
                "message": "This key is out of requests for now. Wait a minute and try again."}
    if resp.status_code != 200:
        return {"ok": False, "field": "henrik_key",
                "message": f"HenrikDev answered with error {resp.status_code}. Try again shortly."}
    try:
        region = str((resp.json().get("data") or {}).get("region") or "").lower()
    except ValueError:
        region = ""
    return {"ok": True, "region": region}


def twitch(client_id: str, secret: str) -> dict[str, Any]:
    if not client_id:
        return {"ok": False, "field": "twitch_id", "message": "Paste your Twitch Client ID."}
    if not secret:
        return {"ok": False, "field": "twitch_secret", "message": "Paste your Twitch Client Secret."}
    try:
        resp = httpx.post(TWITCH, timeout=TIMEOUT, data={
            "client_id": client_id, "client_secret": secret,
            "grant_type": "client_credentials",
        })
    except httpx.HTTPError:
        return {"ok": False, "field": "twitch_id",
                "message": "Couldn't reach Twitch. Check your connection and try again."}
    if resp.status_code == 200:
        return {"ok": True}
    if resp.status_code == 403:
        return {"ok": False, "field": "twitch_secret",
                "message": "Twitch rejected this secret. Click New Secret and copy it again."}
    return {"ok": False, "field": "twitch_id",
            "message": "Twitch doesn't recognise this Client ID. Copy it again."}


def server(url: str, password: str) -> dict[str, Any]:
    try:
        resp = httpx.get(f"{url}/app/status", timeout=TIMEOUT, auth=("otherpov", password),
                         headers={"X-OtherPOV": "app"})
    except httpx.HTTPError:
        return {"ok": False, "field": "server_url",
                "message": "No answer from that address. Is the server on, and on this network?"}
    if resp.status_code == 401:
        return {"ok": False, "field": "server_password",
                "message": "The server rejected this password."}
    try:
        data = resp.json()
        ready = data["settings"]["ready"]
    except (ValueError, KeyError, TypeError):
        return {"ok": False, "field": "server_url",
                "message": "Something answered, but it isn't an OtherPOV server, or it needs updating."}
    return {"ok": True, "ready": bool(ready), "version": str(data.get("version") or "")}
