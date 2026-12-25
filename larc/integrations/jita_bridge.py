"""Isolated, optional Jita bridge (read-only log parser & RacePlan -> smzz_save.json exporter).

Strictly decoupled from the core v2 engine: NEVER automates Jita's Android UI.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path

from ..core.catalog import GameCatalog, canonical_skill_name
from ..core.models import RacePlan

JITA_STYLES = ("end", "late", "pace", "front")
JITA_DISTANCES = ("short", "mile", "middle", "long")
PRIORITY_KEY = "技能优先级"


def build_jita_priority_map(
    plan: RacePlan,
    catalog: GameCatalog,
    *,
    existing_ids: set[str] | None = None,
) -> tuple[dict[str, str], list[dict], list[str]]:
    """Convert a v2 RacePlan's SkillPolicy into Jita's priority dictionary.

    - All known IDs default to '禁用' so Jita won't waste SP on unintended fallback picks.
    - Core skills -> '1', Fallback backups -> '-1', Extra skills -> '-1'.
    - Inherited unique IDs (starting with '1') are flagged automatically.
    """
    policy = plan.skill_policy
    denied = {canonical_skill_name(n) for n in policy.deny}
    all_ids = set(catalog.jita_id_to_name.keys()) | set(existing_ids or ())
    priorities: dict[str, str] = {sid: "禁用" for sid in sorted(all_ids)}

    enabled: list[dict] = []
    missing_ids: list[str] = []
    assigned: set[str] = set()

    def _assign(names: list[str], level: str, group: str) -> None:
        for raw_name in names:
            cname = canonical_skill_name(raw_name)
            if cname in denied or cname in assigned:
                continue
            sid = catalog.jita_id_for(cname)
            if not sid:
                if raw_name not in missing_ids:
                    missing_ids.append(raw_name)
                continue
            priorities[sid] = level
            assigned.add(cname)
            enabled.append({"name": raw_name, "id": sid, "priority": level, "group": group})

    _assign(policy.core, "1", "core")
    _assign(policy.fallback, "-1", "fallback")
    _assign(policy.extra, "-1", "extra")
    return priorities, enabled, missing_ids


def export_jita_preset_copy(
    base_rows: list[dict],
    slot_index: int,
    plan: RacePlan,
    catalog: GameCatalog,
    output_dir: Path,
    *,
    threshold: int = 1300,
) -> dict:
    """Append a configured preset copy to a local `smzz_save.json` without touching the device."""
    if not (0 <= slot_index < len(base_rows)):
        raise ValueError("基础存档索引超出范围")

    copy_row = deepcopy(base_rows[slot_index])
    data = copy_row.setdefault("data", {})
    ui_data = data.setdefault("uiData", {})
    existing_ids = set().union(*(r.get("data", {}).get("uiData", {}).get(PRIORITY_KEY, {}).keys() for r in base_rows))

    priorities, enabled, missing = build_jita_priority_map(plan, catalog, existing_ids=existing_ids)
    ui_data[PRIORITY_KEY] = priorities
    data["单选框_跑法技能"] = JITA_STYLES.index(plan.style)
    dist_idx = JITA_DISTANCES.index(plan.race.distance)
    data["单选框_距离技能"] = dist_idx
    data["单选框_距离技能2"] = dist_idx
    data["输入框_技能点数"] = str(threshold)
    data["输入框_技能点数2"] = str(threshold)
    if any(item["id"].startswith("1") for item in enabled) and plan.skill_policy.buy_inherited_uniques:
        data["多选框_点继承大招"] = True

    copy_row["info"] = f"LArcV2 {plan.id[:14]}"
    out_rows = [*base_rows, copy_row]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = output_dir / f"smzz_save_{plan.id}_{stamp}.local.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "export_path": str(target),
        "preset_name": copy_row["info"],
        "enabled_count": len(enabled),
        "enabled": enabled,
        "missing_ids": missing,
    }
