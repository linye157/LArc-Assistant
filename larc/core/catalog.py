"""Unified static game catalog (races, skills, Jita skill IDs, LArc scenario rules)."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .models import DistanceKey, RaceCondition, StyleKey

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"

SKILL_ALIASES: dict[str, str] = {
    "良好场地○": "良场地○",
    "道恶○": "路况不佳○",
    "圆弧的艺术家": "圆弧艺术家",
    "先手必胜": "先发制人",
}

KIND_BASE_SCORE: dict[str, float] = {
    "early_late_accel": 16.0,
    "late_accel": 15.0,
    "accel": 14.0,
    "unique": 13.5,
    "mid_speed": 12.0,
    "late_speed": 11.5,
    "speed": 11.0,
    "start": 10.5,
    "heal": 10.0,
    "green": 8.5,
    "debuff": 6.0,
}


def distance_bucket(meters: int) -> DistanceKey:
    if meters <= 1400:
        return "short"
    if meters <= 1800:
        return "mile"
    if meters <= 2400:
        return "middle"
    return "long"


def canonical_skill_name(name: str) -> str:
    clean = name.strip()
    return SKILL_ALIASES.get(clean, clean)


def fits_skill(skill: dict[str, Any], race: RaceCondition, style: StyleKey) -> bool:
    """Check whether a skill entry strictly matches the target race and running style."""
    if skill.get("style") and skill["style"] != style:
        return False
    if skill.get("styles") and style not in skill["styles"]:
        return False
    if skill.get("distance") and skill["distance"] != race.distance:
        return False
    if skill.get("distances") and race.distance not in skill["distances"]:
        return False
    if skill.get("surface") and skill["surface"] != race.surface:
        return False
    if skill.get("course") and skill["course"] != race.course:
        return False
    if skill.get("tracks"):
        matched_track = any(
            t[0] == race.course and int(t[1]) == race.meters and t[2] == race.surface
            for t in skill["tracks"]
        )
        if not matched_track:
            return False
    if skill.get("turn") and (not race.turn or skill["turn"] not in race.turn):
        return False
    if skill.get("season") and skill["season"] != race.season:
        return False
    if skill.get("weather") and skill["weather"] != race.weather:
        return False
    if skill.get("ground"):
        if not race.ground:
            return False
        if isinstance(skill["ground"], list):
            if race.ground not in skill["ground"]:
                return False
        elif skill["ground"] != race.ground:
            return False
    if skill.get("standard") and not race.is_standard_distance:
        return False
    if skill.get("nonstandard") and race.is_standard_distance:
        return False
    return True


def skill_value(skill: dict[str, Any], race: RaceCondition, style: StyleKey, stamina_ratio: float = 0.9) -> float:
    """Estimate heuristic utility score of a skill for ranking and knapsack optimization."""
    if not fits_skill(skill, race, style):
        return 0.0
    if "value" in skill and isinstance(skill["value"], (int, float)):
        return float(skill["value"])
    base = KIND_BASE_SCORE.get(str(skill.get("kind", "speed")), 9.0)
    reliability = float(skill.get("reliability", 0.9))
    tier_bonus = 2.5 if skill.get("gold") or skill.get("replaces") else 0.0
    req_bonus = 6.0 if skill.get("required") else 0.0
    if skill.get("kind") == "heal":
        if race.distance in ("short", "mile"):
            base *= 0.35
        elif stamina_ratio < 0.85:
            base *= 1.45
    return round((base + tier_bonus) * reliability + req_bonus, 2)


@dataclass(frozen=True)
class SkillCatalogEntry:
    name: str
    kind: str
    jita_id: str | None
    replaces: str | None
    is_inherited_unique: bool
    raw: dict[str, Any]

    def to_dict(self, race: RaceCondition | None = None, style: StyleKey | None = None) -> dict:
        eligible = fits_skill(self.raw, race, style) if (race and style) else True
        score = skill_value(self.raw, race, style) if (race and style and eligible) else 0.0
        return {
            "name": self.name,
            "kind": self.kind,
            "jita_id": self.jita_id,
            "replaces": self.replaces,
            "is_inherited_unique": self.is_inherited_unique,
            "style": self.raw.get("style", ""),
            "distance": self.raw.get("distance", ""),
            "course": self.raw.get("course", ""),
            "trigger_note": self.raw.get("trigger_note", ""),
            "eligible": eligible,
            "score": score,
        }


class GameCatalog:
    """In-memory indexed read-only catalog loaded from `data/`."""

    def __init__(self, data_dir: Path = DATA_DIR) -> None:
        self.data_dir = data_dir
        self.races: list[RaceCondition] = []
        self.races_by_id: dict[str, RaceCondition] = {}
        self.skills_raw: list[dict[str, Any]] = []
        self.jita_id_to_name: dict[str, str] = {}
        self.name_to_jita_id: dict[str, str] = {}
        self.larc_scenario: dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        races_path = self.data_dir / "races.json"
        if races_path.exists():
            raw_races = json.loads(races_path.read_text(encoding="utf-8"))
            self.races = [RaceCondition(**r) for r in raw_races]
            self.races_by_id = {r.id: r for r in self.races}

        skills_path = self.data_dir / "skills.json"
        if skills_path.exists():
            self.skills_raw = json.loads(skills_path.read_text(encoding="utf-8"))

        jita_path = self.data_dir / "jita-skills.json"
        if jita_path.exists():
            self.jita_id_to_name = json.loads(jita_path.read_text(encoding="utf-8"))
            self.name_to_jita_id = {v: k for k, v in self.jita_id_to_name.items()}

        larc_path = self.data_dir / "larc.json"
        if larc_path.exists():
            self.larc_scenario = json.loads(larc_path.read_text(encoding="utf-8"))

    def jita_id_for(self, name: str) -> str | None:
        return self.name_to_jita_id.get(canonical_skill_name(name))

    def list_skills(
        self,
        *,
        race: RaceCondition | None = None,
        style: StyleKey | None = None,
        extra_skills: list[dict[str, Any]] | None = None,
        only_eligible: bool = False,
        query: str = "",
    ) -> list[dict]:
        merged: dict[str, dict[str, Any]] = {}
        for item in self.skills_raw:
            merged[item["name"]] = dict(item)
        for item in extra_skills or ():
            merged[item["name"]] = dict(item)
        # Also surface inherited uniques from jita-skills.json so users can pick them visually
        for sid, sname in self.jita_id_to_name.items():
            if sid.startswith("1") and sname not in merged:
                merged[sname] = {"name": sname, "kind": "unique", "reliability": 0.95}

        q = query.strip().lower()
        rows: list[dict] = []
        for name, raw in merged.items():
            if q and q not in name.lower() and q not in str(raw.get("trigger_note", "")).lower():
                continue
            sid = self.jita_id_for(name)
            entry = SkillCatalogEntry(
                name=name,
                kind=str(raw.get("kind", "speed")),
                jita_id=sid,
                replaces=raw.get("replaces"),
                is_inherited_unique=bool(sid and sid.startswith("1")),
                raw=raw,
            )
            info = entry.to_dict(race, style)
            if only_eligible and not info["eligible"]:
                continue
            rows.append(info)

        rows.sort(key=lambda r: (-int(r["eligible"]), -float(r["score"]), r["name"]))
        return rows

    def search_races(self, query: str = "") -> list[RaceCondition]:
        q = query.strip().lower()
        if not q:
            return list(self.races)
        return [
            r
            for r in self.races
            if q in r.name.lower()
            or q in r.course.lower()
            or q in r.id.lower()
            or any(q in a.lower() for a in r.aliases)
        ]
