"""Select personal review moments using replay evidence."""

from __future__ import annotations

from typing import Any


def select_moments(
    deaths: list[dict[str, Any]],
    engagements: list[dict[str, Any]],
    units: list[dict[str, Any]],
    alerts: list[dict[str, Any]],
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    owned = {unit["net_id"]: unit for unit in units}
    candidates: list[tuple[float, dict[str, Any]]] = []
    for engagement in engagements:
        casualties = {net_id for team in engagement["teams"] for net_id in team["lost_unit_net_ids"]}
        personal = casualties & owned.keys()
        cost = sum(owned[net_id]["base_cost"] for net_id in personal)
        if not cost:
            continue
        objective = engagement["nearest_objective"]
        candidates.append((cost + 75 * (engagement["objective_flipped_to"] is not None), {
            "kind": "rule", "title": f"{objective} 点附近交战" if objective else "局部交战",
            "battle_s": engagement["start_s"], "start_s": engagement["start_s"],
            "end_s": engagement["end_s"], "map_x": engagement["center_x"], "map_z": engagement["center_z"],
            "summary": f"该切片记录了你方个人 {len(personal)} 个单位阵亡，部署价值共 {cost} 点。",
            "evidence": [f"涉及单位 #{net_id}" for net_id in sorted(personal)],
            "engagement_id": engagement["engagement_id"],
        }))

    for death in deaths:
        unit = owned.get(death["victim_net_id"])
        t = death["battle_s"]
        if t is None or unit is None or not unit["is_zero_value_death"]:
            continue
        net_id = unit["net_id"]
        candidates.append((unit["base_cost"] * 0.9, {
            "kind": "fact", "title": "高造价单位短时零伤害阵亡",
            "battle_s": t, "start_s": max(t - (unit["survival_s"] or 0), 0), "end_s": t,
            "map_x": death["x"], "map_z": None if death["z"] is None else -death["z"],
            "summary": f'{unit["name"]} · {unit["base_cost"]} 点 · 存活 {unit["survival_s"]:g} 秒',
            "evidence": [f'阵亡记录 death:{death["death_idx"]:06d}', f"单位 #{net_id} · {unit['role'] or '职责未知'}"],
            "unit_net_id": net_id,
        }))

    titles = {"lone_tank_death": "装甲伴随支援缺口", "aa_gap_breach": "局部防空覆盖风险",
              "recon_blackout": "局部侦察覆盖风险", "aa_gap": "防空覆盖缺口"}
    for alert in alerts:
        kind = alert["alert_type"]
        if kind not in titles:
            continue
        detail = alert.get("detail", {})
        duration = float(alert["end_s"] - alert["start_s"])
        losses = detail.get("losses", [])
        if not losses and kind in {"aa_gap", "recon_blackout"} and duration < 30:
            continue
        risk_score = 100 + min(duration, 60) + (125 if losses else 0)
        candidates.append((risk_score, {
            "kind": "rule" if kind == "lone_tank_death" else "estimate", "title": titles[kind],
            "battle_s": alert["end_s"], "start_s": alert["start_s"], "end_s": alert["end_s"],
            "map_x": alert["x"], "map_z": alert["z"],
            "summary": f"回放中标记了一段约 {duration:.0f} 秒的局部风险窗口。",
            "evidence": [f"起止 {alert['start_s']:.1f}–{alert['end_s']:.1f} 秒", "时段采样和支援单位见协同与覆盖面板"],
            "unit_net_id": detail.get("victim_net_id", detail.get("unit_net_id")),
        }))

    for entry in entries:
        if (entry.get("delay_vs_nav_s") or 0) < 20 or not entry["alerts"]:
            continue
        candidates.append((125 + min(entry["delay_vs_nav_s"], 60), {
            "kind": "estimate", "title": f'{entry["zone_name"]} 点首波机动',
            "battle_s": entry["entry_s"], "start_s": entry["spawn_s"], "end_s": entry["entry_s"],
            "map_x": entry["entry_x"], "map_z": entry["entry_z"],
            "summary": f'{entry["unit_name"]} 首次入区比路网估算晚 {entry["delay_vs_nav_s"]:.0f} 秒。',
            "evidence": [f"单位 #{entry['unit_net_id']}", f"最长观察停留 {entry['max_stationary_s']:.1f} 秒"],
            "unit_net_id": entry["unit_net_id"],
        }))

    moments: list[dict[str, Any]] = []
    for _, moment in sorted(candidates, key=lambda item: (-item[0], item[1]["battle_s"])):
        if any(abs(moment["battle_s"] - chosen["battle_s"]) < 20 for chosen in moments):
            continue
        moments.append(moment)
        if len(moments) == 3:
            break
    return moments
