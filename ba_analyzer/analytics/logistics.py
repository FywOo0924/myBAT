"""Replay evidence for supply removals. Nearby losses need manual review."""
from __future__ import annotations

import math
import re
from typing import Any

Row = dict[str, Any]


def _number(value: Any) -> float | None:
    return value if isinstance(value, (float, int)) and math.isfinite(value) else None


def supply_outcome(site: Row) -> str:
    """Observed Supply removal payload is one reason byte and four trailing bytes."""
    reason = site["removal_reason_hex"]
    end = site["end_stream_ms"]
    if end is None and reason is None:
        return "open"
    if (end is None or end < site["born_stream_ms"] or not isinstance(reason, str)
            or not re.fullmatch(r"[0-9a-fA-F]{10}", reason)):
        return "unknown"
    return {"14": "exploded", "05": "other", "0a": "other"}.get(reason[:2].lower(), "unknown")


def supply_audit(sites: list[Row], deaths: list[Row], players: list[Row], *,
                 radius_m: float = 100, window_s: float = 2) -> Row:
    """Use one match's unique Supply entities, battle-clock deaths and roster."""
    if not math.isfinite(radius_m) or radius_m <= 0 or not math.isfinite(window_s) or window_s < 0:
        raise ValueError("Invalid supply review radius or time window")
    teams = {p["player_id"]: p["team_id"] for p in players}
    counts = dict(exploded=0, other=0, open=0, unknown=0)
    events = []
    victims = {}
    for site in sites:
        outcome = supply_outcome(site)
        counts[outcome] += 1
        if outcome != "exploded":
            continue
        team = teams.get(site["owner_player_id"])
        t = _number(site["battle_s"])
        x, z = _number(site["x"]), _number(site["map_z"])
        stock = _number(site["stock_kg"])
        stock_ms = site["stock_stream_ms"]
        if (stock is None or stock < 0 or stock_ms is None
                or not site["born_stream_ms"] <= stock_ms < site["end_stream_ms"]):
            stock = None
        nearby = []
        unlocated = 0
        can_compare = t is not None and x is not None and z is not None and team in (0, 1)
        if can_compare:
            for death in deaths:
                if teams.get(death["victim_player_id"]) != team or _number(death["battle_s"]) is None:
                    continue
                delta = death["battle_s"] - t
                if abs(delta) > window_s:
                    continue
                if _number(death["x"]) is None or _number(death["z"]) is None:
                    unlocated += 1
                    continue
                # death_timeline returns Unity z, while site.map_z is already in BAX.
                distance = math.hypot(x - death["x"], z + death["z"])
                if distance > radius_m:
                    continue
                victim = death["victim_net_id"]
                victims[victim] = death["victim_cost"]
                nearby.append({
                    "victim_net_id": victim, "killer_net_id": death["killer_net_id"],
                    "death_idx": death["death_idx"], "cost_points": death["victim_cost"],
                    "distance_m": distance, "delta_s": delta,
                })
        events.append({
            "net_id": site["net_id"], "owner_player_id": site["owner_player_id"],
            "team_id": team, "battle_s": t, "x": x, "map_z": z,
            "end_stream_ms": site["end_stream_ms"], "removal_reason_hex": site["removal_reason_hex"],
            "stock_kg": stock, "stock_age_s": (site["end_stream_ms"] - stock_ms) / 1000 if stock is not None else None,
            "can_compare": can_compare, "nearby_deaths": nearby, "unlocated_death_count": unlocated,
        })
    known = [e["stock_kg"] for e in events if e["stock_kg"] is not None]
    return {
        "site_count": len(sites), "outcomes": counts,
        "known_stock_kg": math.fsum(known) if known else None, "known_stock_count": len(known),
        "radius_m": radius_m, "window_s": window_s,
        "nearby_victim_count": len(victims),
        "nearby_known_cost_points": sum(cost for cost in victims.values() if cost is not None),
        "nearby_unknown_cost_count": sum(cost is None for cost in victims.values()),
        "events": sorted(events, key=lambda e: (e["end_stream_ms"], e["net_id"])),
    }
