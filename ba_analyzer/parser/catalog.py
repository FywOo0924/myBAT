"""Static unit/spec dictionary loaded from cached community data exports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ba_analyzer.terrain.maps import _atomic_write, fetch_github_file


_UNIT_ALIASES = {
    "m1a": ("艾布拉姆斯", "M1"),
    "bradley": ("布雷德利",),
    "leopard 2": ("豹2",),
    "hornet": ("大黄蜂", "F18"),
    "apache": ("阿帕奇", "AH64"),
    "patriot": ("爱国者",),
    "stinger": ("毒刺",),
    "milan": ("米兰",),
    "igla": ("针式",),
}


class StaticCatalog:
    def __init__(self, root: str | Path = "assets/tables"):
        self.root = Path(root).expanduser().resolve()
        self.units: dict[int, dict[str, Any]] = {}
        self.specs: dict[int, dict[str, Any]] = {}
        self.fallback_names: dict[int, str] = {}
        self.ammo: dict[int, dict[str, Any]] = {}
        self.status_limits: dict[str, Any] = {}
        self.game_version = ""

    @property
    def units_path(self) -> Path:
        return self.root / "units.json"

    @property
    def replay_tables_path(self) -> Path:
        return self.root / "replay-tables.json"

    @property
    def status_limits_path(self) -> Path:
        return self.root / "status-limits.json"

    def download(self) -> None:
        if not self.units_path.is_file():
            _atomic_write(self.units_path, fetch_github_file("exusiaiwei/ba-sandbox", "public/units.json"))
        if not self.replay_tables_path.is_file():
            _atomic_write(
                self.replay_tables_path,
                fetch_github_file("JohnJinHM/BAX", "crates/bax-engine/src/replay-tables.json"),
            )
        if not self.status_limits_path.is_file():
            _atomic_write(
                self.status_limits_path,
                fetch_github_file("JohnJinHM/BAX", "crates/bax-engine/src/replay_scene/status-limits.json"),
            )

    def load(self, *, download: bool = False) -> "StaticCatalog":
        if download:
            self.download()
        if not self.units_path.is_file() or not self.replay_tables_path.is_file():
            raise FileNotFoundError("Static unit tables are not cached; run the assets command")
        units_document = json.loads(self.units_path.read_text(encoding="utf-8"))
        tables_document = json.loads(self.replay_tables_path.read_text(encoding="utf-8"))
        self.game_version = str(units_document.get("gameVersion") or "")
        self.units = {int(item["id"]): item for item in units_document.get("units", [])}
        self.specs = {int(item["id"]): item for item in units_document.get("specs", [])}
        self.fallback_names = {
            int(row[0]): str(row[5]).strip()
            for row in tables_document.get("units", [])
            if isinstance(row, list) and len(row) >= 6
        }
        self.ammo = {
            int(row[0]): {
                "id": int(row[0]), "kind": row[1], "trajectory": row[2],
                "speed": row[3], "aoe": row[4], "name": str(row[5]).strip(),
            }
            for row in tables_document.get("ammo", [])
            if isinstance(row, list) and len(row) >= 6
        }
        if self.status_limits_path.is_file():
            self.status_limits = json.loads(self.status_limits_path.read_text(encoding="utf-8"))
        return self

    def unit_name(self, unit_type_id: int) -> str:
        unit = self.units.get(unit_type_id)
        name = str(unit.get("name") or "").strip() if unit else ""
        return name or self.fallback_names.get(unit_type_id) or f"Unit #{unit_type_id}"

    def unit_meta(self, unit_type_id: int) -> dict[str, Any]:
        unit = self.units.get(unit_type_id, {})
        name = self.unit_name(unit_type_id)
        aliases = [alias for fragment, names in _UNIT_ALIASES.items() if fragment in name.lower()
                   for alias in names]
        if name.startswith("Leopard "):
            aliases.append(name.replace("Leopard ", "豹"))
        return {
            "id": unit_type_id,
            "name": name,
            "search_aliases": aliases,
            "category": unit.get("cat"),
            "role": unit.get("role"),
            "type": unit.get("type"),
            "known": bool(unit or unit_type_id in self.fallback_names),
        }

    def deployment_cost(self, unit_type_id: int, option_ids: list[int] | tuple[int, ...] = ()) -> int | None:
        unit = self.units.get(unit_type_id)
        if not unit:
            return None
        cost = int(unit.get("cost") or 0)
        remaining = set(int(option) for option in option_ids)
        for mod in unit.get("mods", []):
            for option in mod.get("opts", []):
                option_id = int(option.get("id") or 0)
                if option_id in remaining:
                    cost += int(option.get("c") or 0)
                    remaining.discard(option_id)
        return cost

    def ammo_name(self, ammo_id: int) -> str:
        return str(self.ammo.get(ammo_id, {}).get("name") or f"Ammo #{ammo_id}")

    def max_health(self, unit_type_id: int, option_ids: list[int] | tuple[int, ...] = ()) -> float | None:
        units = self.status_limits.get("units", {})
        armor = self.status_limits.get("armorOptions", {})
        for option_id in reversed(option_ids):
            if str(option_id) in armor:
                return float(armor[str(option_id)])
        raw = units.get(str(unit_type_id))
        if isinstance(raw, list) and raw and raw[0] is not None:
            return float(raw[0])
        return None

    def spec_name(self, spec_id: int) -> str:
        spec = self.specs.get(spec_id, {})
        return str(spec.get("nameZh") or spec.get("name") or f"Spec #{spec_id}")
