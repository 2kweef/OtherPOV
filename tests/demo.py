"""Invented matches, for tests and for looking at the app without any keys."""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

from clipsvalorant import db

MAP_ID = "00000000-0000-4000-8000-000000000001"
NOW = "2026-01-01T00:00:00+00:00"


def build(path: Path, me: str = "Tester", tag: str = "0001", matches: int = 6) -> None:
    rng = random.Random(7)
    maps = ["Ascent", "Bind", "Haven", "Split", "Lotus", "Icebox", "Sunset", "Pearl"]
    names = ["northpaw", "Quillon", "mintcondition", "BIGLAMP", "sable", "ferrywren", "okonomi", "tallgrass", "dusk"]
    agents = ["Jett", "Sova", "Omen", "Sage", "Raze", "Killjoy", "Reyna", "Breach", "Viper", "Fade"]
    with db.session(path) as c:
        def put(table: str, **row: object) -> None:
            c.execute(f"INSERT OR REPLACE INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))

        put("riot_account", puuid="me", name=me, tag=tag, region="eu", is_me=1, first_seen=NOW, last_seen=NOW)
        for m in range(matches):
            mid, start = f"m{m}", int(time.time()) - 7200 - m * 40000
            won, lost = [(13, 9), (11, 13), (13, 4), (13, 11), (7, 13), (13, 10)][m % 6]
            put("match", id=mid, started_at=NOW, started_at_epoch=start, map=maps[m % 8], map_id=MAP_ID, mode="Competitive",
                queue="competitive", my_team="Blue", my_team_won=int(won > lost), rounds_won=won, rounds_lost=lost, ingested_at=NOW, raw_json="{}")
            tally = {p: [0, 0] for p in ["me", *names]}
            ms = 0
            for r in range(won + lost):
                begin, clock = ms, 35000
                put("round", match_id=mid, round=r, result="Elimination", winning_team="Blue" if r % 5 != 4 and r < won + 3 else "Red", plant_ms=None)
                alive = ["me", *names]
                for n in range(rng.randint(5, 8)):
                    clock += rng.randint(2500, 9000)
                    killer = rng.choice(alive); foes = [p for p in alive if (["me", *names].index(p) < 5) != (["me", *names].index(killer) < 5)]
                    if not foes: break
                    victim = rng.choice(foes); alive.remove(victim); tally[killer][0] += 1; tally[victim][1] += 1
                    put("kill", match_id=mid, round=r, time_in_match_ms=begin + clock, time_in_round_ms=clock, killer_puuid=killer, killer_name=me if killer == "me" else killer,
                        victim_puuid=victim, victim_name=me if victim == "me" else victim, weapon=rng.choice(["Vandal", "Phantom", "Operator", "Sheriff"]),
                        is_mine=int(killer == "me"), x=rng.uniform(1500, 8500), y=rng.uniform(1500, 8500))
                ms = begin + clock + 12000
            for i, p in enumerate(["me", *names]):
                k, d = tally[p]
                put("match_player", match_id=mid, puuid=p, name=me if p == "me" else p, tag=tag, team="Blue" if i < 5 else "Red", agent=agents[i],
                    agent_id="", tier=["Diamond 1", "Ascendant 1", "Platinum 3", "Diamond 2", None, "Immortal 1", "Diamond 3", "Gold 2", "Radiant", "Unrated"][i], kills=k, deaths=d, assists=rng.randint(1, 9), score=k * 220 + 900, headshots=k * 2, bodyshots=k * 5, legshots=k, damage_dealt=k * 148 + 600, is_me=int(p == "me"))
            for j, (kind, label, n) in enumerate([("ace", "Ace", 5), ("clutch", "1v3 clutch", 3), ("triple", "3K", 3)][: 3 - m % 3]):
                put("highlight", match_id=mid, round=2 + j * 5, kind=kind, label=label, kill_count=n, distinct_victims=n, time_in_match_ms=(2 + j * 5) * 90000 + 40000,
                    end_time_in_match_ms=(2 + j * 5) * 90000 + 60000, round_won=1)
            who, vod = names[5 + m % 4], f"99000000{m}"
            put("shared.twitch_channel", id=f"c{m}", login=who, display_name=who, first_seen=NOW, last_seen=NOW)
            put("shared.twitch_vod", id=vod, channel_id=f"c{m}", title="ranked", created_at=NOW, created_epoch=start - 3000, duration_s=14000 if m != 1 else 4300,
                end_epoch=start + 11000, fetched_at=NOW)
            put("encounter", match_id=mid, puuid=who, riot_id=f"{who}#{tag}" if m % 2 == 0 else "", channel_id=f"c{m}", channel_login=who, vod_id=vod, their_team="Red", same_team=int(m == 2),
                verdict="likely" if m == 3 else "confirmed", found_at=NOW, checked_at=NOW, evidence="{}")
            put("match_vod_offset", match_id=mid, vod_id=vod, shift_s=109, method="measured", measured_at=NOW)
    assets = path.parent / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "catalogue.json").write_text(json.dumps({"agents": {}, "maps": [
        {"uuid": MAP_ID, "name": n, "x_multiplier": 0.0001, "y_multiplier": 0.0001, "x_scalar": 0.0, "y_scalar": 0.0, "has_icon": True} for n in maps]}))
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return
    im = Image.new("RGBA", (512, 512), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    for box in [(60, 90, 220, 250), (260, 60, 450, 200), (90, 290, 260, 460), (300, 260, 460, 440), (200, 150, 320, 340)]:
        d.rectangle(box, fill="#3a3f47", outline="#7b828c", width=3)
    im.save(assets / f"map-{MAP_ID}.png")
