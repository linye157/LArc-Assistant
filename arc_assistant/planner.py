from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from math import sqrt
from typing import Any

from .data import DISTANCES, STATS, STAT_LABELS, STYLE

GRADE = dict(zip("GFEDCBAS", range(8)))
STYLE_HP_FACTOR = {"front": 0.95, "pace": 0.89, "late": 1.0, "end": 0.995}
BASE_TARGETS = {
    "short": (1550, 500, 1200, 950, 1150),
    "mile": (1550, 680, 1200, 900, 1150),
    "middle": (1550, 940, 1200, 850, 1100),
    "long": (1550, 1120, 1150, 800, 1100),
}
WEIGHTS = (1.32, 1.11, 0.94, 0.67, 0.91)
CARD_TYPES = (*STATS, "friend", "group")
DEFAULT_TRAIN_COST = {"speed": -20, "stamina": -19, "power": -20,
                      "guts": -22, "wisdom": 5}
SKILL_VALUE = {"heal": 14, "early_late_accel": 21, "mid_speed": 12,
               "late_speed": 11, "green": 8, "start": 10, "other": 5}


def read_skill(skill):
    return skill if isinstance(skill, dict) else {"name": str(skill), "kind": "other"}


def fits_skill(skill, race, style):
    if skill.get("manual_review"):
        return False
    if (skill.get("nonstandard") and race.meters % 400 == 0
            or skill.get("standard") and race.meters % 400 != 0):
        return False
    tracks = skill.get("tracks")
    if tracks and (race.course, race.meters, race.surface) not in {tuple(t) for t in tracks}:
        return False
    fields = {"distance": race.distance, "style": style, "course": race.course,
              "surface": race.surface, "season": race.season,
              "weather": race.weather, "ground": race.ground, "turn": race.turn}
    for key, actual in fields.items():
        required = skill.get(key)
        choices = required if isinstance(required, (list, tuple)) else (required,)
        if required and actual not in choices:
            if key != "turn" or actual.split("·")[0] not in choices:
                return False
    return True


def skill_value(skill, race, style, stamina_ratio=0.85):
    s = read_skill(skill)
    if not fits_skill(s, race, style):
        return 0
    kind = s.get("kind", "other")
    value = SKILL_VALUE.get(kind, 5) * float(s.get("reliability", 0.8)) * float(s.get("strength", 1))
    if s.get("required"):
        value += 1_000
    if kind == "heal":
        return value * (1.30 if race.distance == "long" else 0.80) * (
            1.12 if stamina_ratio < 0.9 else 0.67)
    return value


def skill_sum(skills, race, style):
    best = {}
    for raw in skills:
        skill = read_skill(raw)
        name = skill.get("name")
        if name:
            best[name] = max(best.get(name, 0), skill_value(skill, race, style))
    return sum(sorted(best.values(), reverse=True)[:6])


def target_stats(race, style, skills=(), caps=None, scenario=None):
    values = list(BASE_TARGETS[race.distance])
    values[1] += race.stamina_adjustment + {
        "front": 35, "pace": 60, "late": 0, "end": 5,
    }[style]
    baseline_hp = race.meters + 0.8 * values[1] * STYLE_HP_FACTOR[style]
    recovery = {}
    for raw in skills:
        skill = read_skill(raw)
        if skill.get("kind") == "heal" and fits_skill(skill, race, style):
            name = skill.get("name", "")
            fraction = float(skill.get("recovery", 0))
            reliability = float(skill.get("reliability", 0.8))
            recovery[name] = max(recovery.get(name, 0), fraction * reliability)
    equivalent = sum(recovery.values()) * baseline_hp / (0.8 * STYLE_HP_FACTOR[style])
    values[1] -= round(min(180 if race.distance in {"middle", "long"} else 80, equivalent * 0.65))
    if scenario:
        values[1] = max(720, values[1])
        caps = caps or scenario.get("stat_caps")
    return {key: min(value, (caps or {}).get(key, value))
            for key, value in zip(STATS, values)}


def _aptitudes(uma, race, style):
    aptitude = uma["aptitude"]
    return tuple(GRADE.get(str(aptitude.get(key, "G")).upper(), 0)
                 for key in (race.surface, race.distance, style))


def _borrowed(row):
    return row.get("source", "own") == "borrow"


def _factor_score(parent, race, style):
    f = parent.get("factors", {})
    useful = f.get(race.distance, 0) * 3.8 + f.get(race.surface, 0) * 2.1 + f.get(style, 0)
    values = [f.get(key, 0) for key in STATS]
    useful += sum(v * w for v, w in zip(values, WEIGHTS))
    useful += f.get("stamina", 0) * (0.9 if race.distance == "long" else 0.1)
    return useful + 0.37 * skill_sum(parent.get("skills", ()), race, style)


def best_parents(parents, uma, race, style):
    usable = [(row, _factor_score(row, race, style))
              for row in parents if row.get("character_id") != uma["character_id"]]
    ordered = sorted(usable, key=lambda item: -item[1])
    best, score = (), 0
    for (first, fs), (second, ss) in combinations(ordered, 2):
        if first["character_id"] == second["character_id"] or (_borrowed(first) and _borrowed(second)):
            continue
        pair_score = fs + ss
        for parent in (first, second):
            pair_score += float(parent.get("compatibility", {}).get(uma["character_id"], 0)) * 0.08
        if pair_score > score or not best:
            best, score = (first, second), pair_score
    return best, score


def _card_utility(card, race, style, scenario):
    rarity = {"R": 0, "SR": 1.4, "SSR": 3.0}[card.get("rarity", "SSR")]
    level_score = (card["level"] - 20) * 0.38
    effects = card.get("effects", {})
    estimated = (float(effects.get("training", 0)) * 0.21
                 + float(effects.get("friendship", 0)) * 0.09
                 + float(effects.get("specialty", 0)) * 0.047
                 + float(effects.get("initial_bond", 0)) * 0.07)
    linked = (scenario.get("support_bonuses", {}).get(card["character_id"], 0)
              if card["type"] == "friend" else 0)
    factor = card.get("manual_quality", 0)
    return (8 + level_score + rarity + estimated + linked + factor
            + 0.25 * skill_sum(card.get("skills", ()), race, style))


def best_deck(cards, uma, race, style, scenario, parents):
    categories = defaultdict(list)
    for card in cards:
        if (card["character_id"] != uma["character_id"]
                and card["type"] not in scenario.get("excluded_card_types", ())):
            categories[card["character_id"]].append(
                (card, _card_utility(card, race, style, scenario), CARD_TYPES.index(card["type"])))
    # Keep the best partial deck for a type-count vector and borrow count.
    # Character groups are processed once, so no future candidate can conflict with its members.
    empty = (0,) * len(CARD_TYPES)
    states = {(empty, 0): (0.0, ())}
    for group in categories.values():
        new = states.copy()
        for (counts, borrowed), (score, chosen) in states.items():
            if len(chosen) == 6:
                continue
            for card, value, index in group:
                new_borrowed = borrowed + int(_borrowed(card))
                if new_borrowed > 1:
                    continue
                updated = tuple(n + (i == index) for i, n in enumerate(counts))
                state = (updated, new_borrowed)
                if state not in new or score + value > new[state][0]:
                    new[state] = score + value, (*chosen, card)
        states = new
    preferred = (2.4, (1.15 if race.distance == "long" else
                       0.95 if race.distance == "middle" else 0.2),
                 0.35, 0.4, 1.25, 0.85, 0)
    if sum(p.get("factors", {}).get("stamina", 0) for p in parents) >= 10:
        preferred = (preferred[0], preferred[1] - 0.35, *preferred[2:])
    penalty = (7, 10 if race.distance == "long" else 6, 3, 3, 7, 7, 4)

    def objective(item):
        (counts, _borrowed_count), (score, chosen) = item
        distance = sum(w * (n - target) ** 2
                       for n, target, w in zip(counts, preferred, penalty))
        return len(chosen), score - distance

    best = max(states.items(), key=objective)
    return best[1][1], objective(best)[1]


@dataclass
class Plan:
    uma: dict
    style: str
    deck: tuple
    parents: tuple
    targets: dict
    score: float
    grades: tuple
    skills: tuple
    notes: tuple = ()
    training_bias: dict = field(default_factory=dict)
    evolutions: dict = field(default_factory=dict)
    training_milestones: tuple[dict, ...] = ()

    @property
    def ready(self):
        return len(self.deck) == 6 and len(self.parents) == 2


def _validate_inventory(inventory):
    if not isinstance(inventory, dict):
        raise ValueError("资产 JSON 最外层应为对象")
    for section in ("characters", "supports", "parents"):
        rows = inventory.get(section, [])
        if not isinstance(rows, list):
            raise ValueError(f"{section} 必须是数组")
        ids = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"{section} 的每一项应是对象")
            for name in ("id", "name", "character_id"):
                if not isinstance(row.get(name), str) or not row[name].strip():
                    raise ValueError(f"{section} 中缺少 {name}")
            if row["id"] in ids:
                raise ValueError(f"{section} 中存在重复 ID {row['id']}")
            ids.add(row["id"])
            if row.get("source", "own") not in {"own", "borrow"}:
                raise ValueError(f"{row['name']} 的 source 应为 own 或 borrow")
            if section == "characters" and not isinstance(row.get("aptitude"), dict):
                raise ValueError(f"{row['name']} 缺少 aptitude")
            if section == "supports":
                if row.get("type") not in CARD_TYPES or row.get("rarity", "SSR") not in {"R", "SR", "SSR"}:
                    raise ValueError(f"{row['name']} 的卡种或稀有度无效")
                if type(row.get("level")) is not int or not 1 <= row["level"] <= 50:
                    raise ValueError(f"{row['name']} 的卡等级需为 1–50")


def make_plans(inventory, race, scenario, limit=8):
    _validate_inventory(inventory)
    eligible = [u for u in inventory.get("characters", []) if not _borrowed(u)]
    if not eligible:
        raise ValueError("请在资产中加入至少一位已拥有的养成马娘")
    plans = []
    for uma in eligible:
        for style in STYLE:
            grades = _aptitudes(uma, race, style)
            if min(grades) < GRADE["B"]:
                continue
            parents, parents_value = best_parents(inventory.get("parents", []), uma, race, style)
            deck, deck_score = best_deck(inventory.get("supports", []), uma, race, style, scenario, parents)
            own_skills = uma.get("skills", ())
            sources = (*deck, *parents)
            learned = tuple(s for row in sources for s in row.get("skills", ()))
            skills = (*own_skills, *learned)
            grow = uma.get("growth", {})
            growth = sum(float(grow.get(k, 0)) * w for k, w in zip(STATS, WEIGHTS))
            aptitude = sum(22 * q for q in grades)
            distance_stars = sum(p.get("factors", {}).get(race.distance, 0) for p in parents)
            surface_stars = sum(p.get("factors", {}).get(race.surface, 0) for p in parents)
            notes = []
            for key, grade, stars in zip(("场地", "距离"), grades, (surface_stars, distance_stars)):
                if grade < GRADE["A"]:
                    aptitude -= 24 if stars >= 1 else 95
                    notes.append(f"{key}适性 B，" + ("需确认开局继承升至 A" if stars else "当前种马缺少对应红因子"))
            if grades[2] < GRADE["A"]:
                notes.append("跑法适性 B，注意智力补正")
            if race.distance == "long":
                notes.append("长距离优先耐力与可靠回复")
            if len(deck) != 6 or len(parents) != 2:
                notes.append(f"资产不足：协助卡 {len(deck)}/6，种马 {len(parents)}/2")
            score = (aptitude + deck_score + parents_value * 0.42 + growth * 0.19
                     + skill_sum(own_skills, race, style) * 0.75
                     + skill_sum(skills, race, style) * 0.22)
            plans.append(Plan(uma, style, deck, parents,
                              target_stats(race, style, skills, scenario=scenario),
                              score, grades, skills, tuple(notes)))
    if not plans:
        raise ValueError("当前资产中没有场地、距离和跑法均达到 B 的候选")
    return sorted(plans, key=lambda p: (p.ready, p.score), reverse=True)[:limit]


@dataclass
class Action:
    id: str
    kind: str
    label: str
    gains: dict[str, int] = field(default_factory=dict)
    failure: int = 0
    energy: int = 0
    bond: int = 0
    gauge: int = 0
    aptitude_points: int = 0
    supporters: int = 0
    skill_points: int = 0
    mood: int = 0
    members: int = 0
    tier: str = ""
    must: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class State:
    turn: int
    stats: dict[str, int]
    energy: int
    mood: int = 0
    aptitude_points: int = 0
    supporters: int | None = None
    ss_wins: int | None = None
    skill_points: int | None = None
    ailments: bool = False
    aptitudes: dict[str, int] = field(default_factory=dict)
    fans_needed: int | None = None

    def __post_init__(self):
        if (type(self.turn) is not int or not 1 <= self.turn <= 67
                or type(self.energy) is not int or not 0 <= self.energy <= 100
                or set(self.stats) != set(STATS)
                or any(type(v) is not int or not 0 <= v <= 2400 for v in self.stats.values())):
            raise ValueError("回合、体力或五维属性超出范围")

    @property
    def overseas(self):
        return 37 <= self.turn <= 43 or 61 <= self.turn <= 67

    @property
    def date(self):
        month, half = divmod((self.turn - 1) % 24, 2)
        return f"第{(self.turn - 1) // 24 + 1}年 {month+1}月{'前半' if half == 0 else '后半'}"


def next_race(turn, scenario):
    return next((race for race in scenario["mandatory"] if race["turn"] >= turn), None)


def _progress_weight(key, state, plan, mandatory):
    i = STATS.index(key)
    weight = WEIGHTS[i] * plan.training_bias.get(key, 1)
    target = plan.targets[key]
    progress = state.stats[key] / max(target, 1)
    expected = 0.18 + state.turn / 67 * 0.82
    if progress >= 1:
        return weight * 0.11
    boost = min(0.60, max(-0.24, (expected - progress) * 1.6))
    if key == "stamina" and (target >= 1000 or mandatory and mandatory["turn"] - state.turn < 4):
        boost += 0.24 if progress < expected else 0
    if key == "stamina" and target >= 1250 and state.turn >= 50:
        # Late in a 3200m-class build, additional flat pace is less valuable than closing a large endurance gap.
        boost += min(.65, max(0., (expected - progress) * 2.2))
    if mandatory and mandatory["turn"] - state.turn <= 3 and key in {"speed", "power"}:
        boost += 0.15
    return weight * (1 + boost)


def upgrade_value(action, state, scenario):
    key = action.meta.get("aptitude")
    level = action.meta.get("level")
    if key not in scenario["aptitudes"] or level not in (2, 3):
        return None
    spec = scenario["aptitudes"][key]
    if state.aptitudes.get(key) != level - 1:
        return None
    cost = spec.get(f"lv{level}")
    if not cost or cost != action.meta.get("cost", cost) or cost > state.aptitude_points:
        return None
    upcoming = next_race(state.turn, scenario)
    required = upcoming and key in upcoming.get("required", [])
    # Protect the next two overseas gates (e.g. reserve for the Arc before Foy).
    upcoming_gates = [r for r in scenario["mandatory"] if r["turn"] >= state.turn and r.get("required")][:2]
    reserved = {k for race in upcoming_gates for k in race["required"]
                if state.aptitudes.get(k, 1) < 2 and (k != key or level != 2)}
    reserve = sum(scenario["aptitudes"][k].get("lv2", 0) for k in reserved)
    if level == 2 and required:
        offset = upcoming["turn"] - state.turn
        urgent = offset <= 1
        return 55 + spec.get("priority", 0) + (90 if urgent else 0), "解除即将到来的海外赛事减益"
    final = next((race for race in upcoming_gates if race.get("final")), None)
    reward = final.get("reward_aptitude") if final else None
    if reward and state.aptitudes.get(reward) == 1 and state.turn >= final["turn"] - 6:
        if key == reward and level == 2 and state.aptitude_points - cost >= reserve:
            if state.turn >= final["turn"] - 1:
                return 120, "提高最终赛事结算的属性奖励"
        if key != reward:
            reserve += scenario["aptitudes"][reward]["lv2"]
    if state.aptitude_points - cost < reserve:
        return None
    if level == 2 and key in {"expedition", "mental"} and state.turn < 57:
        return 41, "解锁长期收益的下一级"
    if level == 3 and key in {"expedition", "mental"} and state.turn < 59:
        return 62, "尽早取得长期技能点或友情训练加成"
    if level == 3 and state.overseas and state.turn not in {41, 43, 65, 67}:
        return 30 + spec.get("priority", 0) * 0.2, "剩余远征训练加成"
    return None


def score_actions(state, actions, plan, scenario, max_failure=15):
    scored = []
    mandatory = next_race(state.turn, scenario)
    last_training = bool(mandatory and mandatory.get("final") and mandatory["turn"] == state.turn + 1)
    departure = next((turn for turn in scenario.get("expedition_starts", ())
                      if 0 < turn - state.turn <= 2), None)
    milestones = [m for m in plan.training_milestones
                  if m.get("from_turn", 1) <= state.turn < m["before_turn"]]
    for action in actions:
        if action.failure > max_failure or action.kind == "train" and state.ailments:
            continue
        if action.kind == "upgrade":
            result = upgrade_value(action, state, scenario)
            if result is not None:
                scored.append((result[0], action, result[1]))
            continue
        gain = 0
        for i, key in enumerate(STATS):
            amount = action.gains.get(key, 0)
            remaining = max(0, plan.targets[key] - state.stats[key])
            useful = min(remaining, amount)
            gain += (_progress_weight(key, state, plan, mandatory) * useful
                     + .11 * WEIGHTS[i] * (amount - useful))
        for milestone in milestones:
            key = milestone["stat"]
            shortfall = max(0, milestone["target"] - state.stats[key])
            # A planning bonus, not a hard threshold or an instruction to force a risky action.
            urgency = 0.65 + 0.35 * max(0, 1 - (milestone["before_turn"] - state.turn) / 12)
            gains_to_target = min(shortfall, max(0, action.gains.get(key, 0)))
            gain += WEIGHTS[STATS.index(key)] * gains_to_target * milestone["bonus"] * urgency
        failure = action.failure * 0.01
        energy_need = (0.53 + max(0, 64 - state.energy) / 82) * (1.34 if state.overseas else 1)
        energy_delta = max(-state.energy, min(action.energy, 100 - state.energy))
        energy = 0 if last_training else energy_delta * energy_need
        if departure:
            before = min(70, state.energy)
            after = min(70, state.energy + energy_delta)
            energy += (after - before) * (1.55 if departure == state.turn + 1 else .74)
        bond = action.bond * max(0.18, (44 - state.turn) / 43) * 3.8
        gauge = 0 if state.overseas else action.gauge * (1.75 if state.turn < 54 else 0.70)
        aptitude = action.aptitude_points * (0.22 if state.turn <= 59 else 0.09)
        next_support = next((t for t in scenario["supporter_goals"] if t["turn"] >= state.turn), None)
        pressure = next_support and state.supporters is not None and state.supporters < next_support["amount"]
        supporters = min(action.supporters, 6000) * (0.006 if pressure else 0.0015)
        mood = max(-4, min(action.mood, 4 - state.mood)) * (5.8 if state.turn < 57 else 3)
        total = (gain + bond + gauge + aptitude + supporters + action.skill_points * 0.51
                 + energy + mood) * (1 - failure) - 43 * failure
        reason = f"五维 {gain:.1f}｜体力 {energy:+.1f}｜羁绊/充能 {bond+gauge:.1f}｜适应点 {aptitude:.1f}"
        if action.kind == "ss":
            if state.overseas or action.members < 3:
                continue
            total += (12 if action.members == 5 else -6) + (18 if action.tier == "SSS" else 0)
            if action.meta.get("charming") and state.turn <= 18:
                total += 35
            if state.ss_wins is not None and state.ss_wins < 40 and 43 <= state.turn <= 59:
                total += 12
            reason = f"{action.tier or 'SS'} {action.members}人｜" + reason
        if action.kind == "medical" and state.ailments:
            total += 180
            reason = "治疗已识别的负面状态"
        if action.kind == "race" and mandatory and mandatory["turn"] == state.turn and action.must:
            total += 1_000
            reason = "剧本目标赛事"
        if action.kind in {"train", "rest", "outing", "medical", "ss", "race"}:
            if state.energy + action.energy < 12 and action.kind == "train":
                total -= (12 - state.energy - action.energy) * 0.8
            scored.append((round(total, 2), action, reason))
    return sorted(scored, key=lambda item: -item[0])


def recommend_skills(skills, learned, points, state, plan, race):
    stamina = state.stats["stamina"] / max(1, plan.targets["stamina"])
    candidates = []
    known = tuple(read_skill(raw) for raw in skills)
    learned_families = {s.get("family") for s in known if s["name"] in learned and s.get("family")}
    for skill in known:
        if skill.get("family") in learned_families or skill["name"] in learned or type(skill.get("cost")) is not int or skill["cost"] <= 0:
            continue
        if skill.get("replaces") in learned:
            continue
        value = skill_value(skill, race, plan.style, stamina)
        if value > 0:
            candidates.append((skill, value))
    # Skills in a replacement family share one choice. Upper-tier skills may
    # list the already learned lower tier under "requires" when relevant.
    groups = defaultdict(list)
    for skill, value in candidates:
        if skill.get("requires") and skill["requires"] not in learned:
            continue
        groups[skill.get("family", skill["name"])].append((skill, value))
    budget = max(0, min(5000, int(points)))
    # Start accelerators with activate_count_start>=3 cannot count themselves.
    max_requirement = max((int(skill.get("requires_start_count", 0)) for group in groups.values()
                           for skill, _ in group), default=0)
    learned_count = min(max_requirement, len({entry["name"] for entry in map(read_skill, plan.skills)
                        if entry.get("start_trigger") and entry["name"] in learned and fits_skill(entry, race, plan.style)}))
    dp = {(0, learned_count, 0): (0.0, ())}
    for group in groups.values():
        updates = dp.copy()
        for (spent, starts, need), (value, selections) in dp.items():
            for skill, skill_score in group:
                cost = spent + skill["cost"]
                if cost > budget:
                    continue
                requirement = int(skill.get("requires_start_count", 0))
                gained = int(bool(skill.get("start_trigger")) and not requirement)
                key = (cost, min(max_requirement, starts + gained), max(need, requirement))
                if value + skill_score > updates.get(key, (-1, ()))[0]:
                    updates[key] = value + skill_score, (*selections, skill)
        dp = updates
    best = max((key for key in dp if key[2] <= key[1]), key=lambda key: (dp[key][0], -key[0]))
    return sorted(dp[best][1],
                  key=lambda skill: -skill_value(skill, race, plan.style, stamina) / sqrt(skill["cost"]))
