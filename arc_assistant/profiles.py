"""Portable, validated local race plans. Profile data never executes source code."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from .data import DATA, STATS, STYLE, Race, normalized, read_json
from .vision import ReadError

PROFILE_DIR = DATA / "profiles"
START_COUNT = re.compile(r"\s*activate_count_start\s*>=\s*([1-6])\s*\Z")


def _source(value):
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname) and not (parsed.username or parsed.password)


def _names(values):
    return isinstance(values, list) and values and all(isinstance(x, str) and x.strip() for x in values)


@dataclass(frozen=True)
class RunProfile:
    id: str
    race: Race
    style: str
    scenario: str
    character: str
    costume: str
    targets: dict
    skills: tuple[dict, ...]
    events: tuple[dict, ...]
    sources: tuple[str, ...]
    target_basis: str
    revision: str
    training_bias: dict = field(default_factory=dict)
    evolutions: dict = field(default_factory=dict)
    training_milestones: tuple[dict, ...] = ()

    @property
    def identity(self):
        return self.id + ':' + self.revision

    def apply(self, career, plan, layout):
        if (self.scenario != career.scenario or self.style != career.style
                or normalized(self.character) != normalized(career.character)
                or self.costume and normalized(self.costume) != normalized(career.costume)):
            raise ReadError(f"方案要求 {self.costume} {self.character} · {STYLE[self.style]}，与当前局不符")
        names = {normalized(c.get("title")) for c in career.deck}
        overrides = [e for e in self.events if all(normalized(t) in names for t in e.get("cards", ())) ]
        for row in overrides:
            rule = {**row, "race": self.race.id, "style": self.style}
            titles = {normalized(t) for t in row["titles"]}
            original = [e for e in layout.get("events", []) if not titles.intersection(
                normalized(t) for t in e.get("titles", [e.get("title", "")]))]
            layout["events"] = [*original, rule]
        catalog = {normalized(s["name"]): s for s in plan.skills if isinstance(s, dict)}
        for skill in self.skills:
            key = normalized(skill["name"])
            catalog[key] = {**catalog.get(key, {}), **skill}
        return replace(plan, targets=dict(self.targets), skills=tuple(catalog.values()),
                       training_bias=dict(self.training_bias), evolutions=dict(self.evolutions),
                       training_milestones=tuple(dict(m) for m in self.training_milestones))


def load_profile(path):
    raw = read_json(path)
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("方案的 schema_version 必须为 1")
    key = raw.get("id", "")
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", key):
        raise ValueError("方案 ID 只允许小写字母、数字和连字符")
    race = Race(**raw["race"])
    style = raw.get("style")
    if style not in STYLE or not raw.get("scenario") or not raw.get("character"):
        raise ValueError("方案必须指定剧本、角色及有效跑法")
    targets = raw.get("targets", {})
    if set(targets) != set(STATS) or any(type(n) is not int or not 1 <= n <= 2500 for n in targets.values()):
        raise ValueError("须填写五维各自的正整数目标")
    training_bias = raw.get("training_bias", {})
    if (not isinstance(training_bias, dict) or set(training_bias) - set(STATS)
            or any(type(weight) not in (int, float) or not .5 <= weight <= 2
                   for weight in training_bias.values())):
        raise ValueError("training_bias 仅接受五维字段，倍率须在 0.5–2 之间")
    milestones = raw.get("training_milestones", [])
    if (not isinstance(milestones, list) or any(
            not isinstance(m, dict)
            or not {"stat", "target", "before_turn", "bonus"} <= set(m)
            or set(m) - {"stat", "target", "before_turn", "bonus", "from_turn"}
            or not isinstance(m["stat"], str) or m["stat"] not in STATS
            or type(m["target"]) is not int or not 1 <= m["target"] <= targets[m["stat"]]
            or type(m["before_turn"]) is not int or not 2 <= m["before_turn"] <= 67
            or type(m.get("from_turn", 1)) is not int or not 1 <= m.get("from_turn", 1) < m["before_turn"]
            or type(m["bonus"]) not in (int, float) or not 0 < m["bonus"] <= 4
            for m in milestones)):
        raise ValueError("training_milestones 须指定五维字段、目标、有效回合窗口及 0–4 的训练奖励倍率")
    if len({m["stat"] for m in milestones}) != len(milestones):
        raise ValueError("training_milestones 当前每项属性仅能指定一个阶段目标")
    if not isinstance(raw.get("target_basis"), str) or not raw["target_basis"].strip():
        raise ValueError("target_basis 必须说明面板目标的假设和依据")
    if not _names(raw.get("sources")) or not all(map(_source, raw["sources"])):
        raise ValueError("须填写至少一个 HTTPS 资料出处")
    skills = []
    for data in raw.get("skills", []):
        s = dict(data)
        if not _names([s.get("name")]) or not _source(s.get("source")):
            raise ValueError("技能必须注明国服名及资料出处")
        if "trigger_code" in s:
            if not isinstance(s["trigger_code"], str):
                raise ValueError("trigger_code 必须为文字")
            match = START_COUNT.fullmatch(s["trigger_code"])
            if match:
                n = int(match[1])
                if s.get("requires_start_count", n) != n:
                    raise ValueError(f"{s['name']} 的序盘触发次数与代码矛盾")
                s["requires_start_count"] = n
                s["start_trigger"] = False
            elif "requires_start_count" in s:
                raise ValueError(f"无法将 {s['name']} 的代码对应到序盘前置；请核对资料")
            else:
                s["manual_review"] = True
        if "requires_start_count" in s and (type(s["requires_start_count"]) is not int or not 1 <= s["requires_start_count"] <= 6):
            raise ValueError("序盘触发次数须为 1–6 的整数")
        skills.append(s)
    evolution_rows = raw.get("evolutions", [])
    if not isinstance(evolution_rows, list):
        raise ValueError("evolutions 须为规则列表")
    evolutions = {}
    for row in evolution_rows:
        if (not isinstance(row, dict) or not _names([row.get("base"), row.get("name")])
                or not _source(row.get("source"))):
            raise ValueError("进化规则需注明原技能、进化技能和 HTTPS 来源")
        base, name = normalized(row["base"]), normalized(row["name"])
        if not base or not name or base == name or base in evolutions or name in {normalized(v) for v in evolutions.values()}:
            raise ValueError("进化规则不能有重复或相同的原技能、进化技能")
        evolutions[base] = row["name"]
    events = []
    for data in raw.get("events", []):
        if (not isinstance(data, dict) or not _names(data.get("titles")) or not _source(data.get("source"))
                or "cards" in data and not _names(data["cards"])):
            raise ValueError("事件需注明准确标题和 HTTPS 来源")
        if "outcomes" in data:
            outcomes = data["outcomes"]
            if ("options" in data or not isinstance(outcomes, dict) or len(outcomes) not in {2, 3}
                    or not _names(list(outcomes)) or not _names(list(outcomes.values()))
                    or len({normalized(label) for label in outcomes}) != len(outcomes)
                    or not all(map(normalized, outcomes))):
                raise ValueError("事件 outcomes 需包含两或三个不同的选项原文及完整效果，不能与 options 共用")
        elif not _names(data.get("options")):
            raise ValueError("事件需注明所选选项原文")
        events.append({k: data[k] for k in ("titles", "options", "outcomes", "label", "cards", "source") if k in data})
    compact = json.dumps(raw, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    rev = hashlib.sha256(compact.encode()).hexdigest()[:12]
    return RunProfile(key, race, style, raw["scenario"], raw["character"], raw.get("costume", ""),
                      targets, tuple(skills), tuple(events), tuple(raw["sources"]), raw["target_basis"], rev, training_bias, evolutions, tuple(milestones))


def available_profiles():
    return tuple(sorted(PROFILE_DIR.glob("*.json")))
