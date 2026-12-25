"""Pure decision algorithms for Daily Legend selection, Skill optimization, Parents, and LArc Training."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .catalog import canonical_skill_name, fits_skill, skill_value
from .models import (
    LegendCandidate,
    ParentAsset,
    RacePlan,
    STAT_KEYS,
    STAT_LABELS,
    StatKey,
    SupportAsset,
)

APTITUDE_RANK: dict[str, int] = {"S": 8, "A": 7, "B": 6, "C": 5, "D": 4, "E": 3, "F": 2, "G": 1, "?": 0}


# ---------------------------------------------------------------------------
# 1. Daily Legend / Daily Race Racer Selection (Fixes 问题.txt #1)
# ---------------------------------------------------------------------------
def select_legend_racer(
    candidates: Iterable[LegendCandidate],
    *,
    min_distance_grade: str = "A",
) -> LegendCandidate | None:
    """Select the best racer strictly prioritizing **distance aptitude (S > A)** over rating.

    Never selects an F-aptitude trainee merely because it has a higher rating.
    Tie-breakers: distance aptitude > surface aptitude > rating.
    """
    min_rank = APTITUDE_RANK.get(min_distance_grade.upper(), 7)
    qualified = [
        c for c in candidates if APTITUDE_RANK.get(c.distance_grade.upper(), 0) >= min_rank
    ]
    if not qualified:
        return None
    return max(
        qualified,
        key=lambda c: (
            APTITUDE_RANK.get(c.distance_grade.upper(), 0),
            APTITUDE_RANK.get(c.surface_grade.upper(), 0),
            c.rating,
        ),
    )


@dataclass(frozen=True)
class LegendCardOption:
    name: str
    page_index: int
    point: tuple[int, int]
    missing_shards: int | None  # None means already unlocked / no shard gap
    is_hishi: bool = False


def select_legend_target_card(
    cards: Iterable[LegendCardOption],
    *,
    prefer_hishi: bool = False,
) -> LegendCardOption | None:
    """Pick Hishi Akebono if requested and present; otherwise pick the locked card with fewest missing shards."""
    all_cards = list(cards)
    if prefer_hishi:
        hishi = [c for c in all_cards if c.is_hishi]
        if hishi:
            return hishi[0]
    locked = [c for c in all_cards if c.missing_shards is not None and c.missing_shards > 0]
    if not locked:
        return None
    return min(locked, key=lambda c: (c.missing_shards or 9999, c.page_index))


# ---------------------------------------------------------------------------
# 2. Visual Skill Policy & Discounted Shop Knapsack (Fixes 问题.txt #2)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ShopSkillOffer:
    name: str
    cost: int
    already_learned: bool = False


@dataclass(frozen=True)
class PurchasePlan:
    selected: list[ShopSkillOffer]
    total_cost: int
    remaining_sp: int
    missing_core: list[str]
    skipped_mutual_exclusion: list[str]


def optimize_skill_purchases(
    offers: Iterable[ShopSkillOffer],
    plan: RacePlan,
    available_sp: int,
    *,
    catalog_skills: dict[str, dict] | None = None,
) -> PurchasePlan:
    """Choose the optimal set of skills from live discounted shop offers.

    Rules enforced:
    1. Denied skills are never purchased.
    2. Core skills are bought strictly in declared order first.
    3. If any core skill is missing from the shop, reserve `skill_policy.reserve_sp`.
    4. Gold/white mutual exclusion: if a gold skill (with `replaces`) is learned or selected,
       its lower white version is automatically skipped.
    5. Remaining SP is allocated to `fallback` and `extra` skills via exact 0/1 knapsack.
    """
    policy = plan.skill_policy
    denied = {canonical_skill_name(n) for n in policy.deny}
    skill_meta: dict[str, dict] = dict(catalog_skills or {})
    for s in plan.custom_skills:
        skill_meta[canonical_skill_name(s["name"])] = s

    learned = {canonical_skill_name(o.name) for o in offers if o.already_learned}
    buyable: dict[str, ShopSkillOffer] = {}
    for offer in offers:
        cname = canonical_skill_name(offer.name)
        if offer.already_learned or cname in denied or offer.cost <= 0:
            continue
        buyable[cname] = offer

    selected: list[ShopSkillOffer] = []
    selected_names: set[str] = set()
    skipped_me: list[str] = []
    remaining = int(available_sp)

    # Track replaced white skills for already learned gold skills
    superseded: set[str] = set()
    for lname in learned:
        rep = skill_meta.get(lname, {}).get("replaces")
        if rep:
            superseded.add(canonical_skill_name(rep))

    # Pass 1: Core skills in exact priority order
    missing_core: list[str] = []
    for raw_name in policy.core:
        cname = canonical_skill_name(raw_name)
        if cname in denied or cname in learned or cname in selected_names:
            continue
        offer = buyable.get(cname)
        if offer is None:
            missing_core.append(raw_name)
            continue
        if offer.cost <= remaining:
            selected.append(offer)
            selected_names.add(cname)
            remaining -= offer.cost
            rep = skill_meta.get(cname, {}).get("replaces")
            if rep:
                superseded.add(canonical_skill_name(rep))
        else:
            missing_core.append(raw_name)

    # Reserve SP if core skills are still unacquired
    spendable = max(0, remaining - (policy.reserve_sp if missing_core else 0))

    # Pass 2: Fallback & Extra pool via 0/1 knapsack (scale cost by gcd/5 for speed)
    pool_names = list(dict.fromkeys([*policy.fallback, *policy.extra]))
    candidates: list[tuple[ShopSkillOffer, float]] = []
    for raw_name in pool_names:
        cname = canonical_skill_name(raw_name)
        if cname in denied or cname in learned or cname in selected_names:
            continue
        if cname in superseded:
            skipped_me.append(raw_name)
            continue
        offer = buyable.get(cname)
        if offer is None or offer.cost > spendable:
            continue
        meta = skill_meta.get(cname, {"name": raw_name, "kind": "speed"})
        if meta and not fits_skill(meta, plan.race, plan.style):
            continue
        val = skill_value(meta, plan.race, plan.style)
        if raw_name in policy.fallback:
            val += 4.0
        candidates.append((offer, max(1.0, val)))

    # Exact DP knapsack over discrete SP units (max ~3000 SP -> <1 ms)
    dp = [0.0] * (spendable + 1)
    choice: list[list[int]] = [[] for _ in range(spendable + 1)]
    for idx, (offer, val) in enumerate(candidates):
        c = offer.cost
        for cap in range(spendable, c - 1, -1):
            if dp[cap - c] + val > dp[cap]:
                dp[cap] = dp[cap - c] + val
                choice[cap] = choice[cap - c] + [idx]

    best_cap = max(range(spendable + 1), key=lambda cap: dp[cap])
    for idx in choice[best_cap]:
        offer, _ = candidates[idx]
        cname = canonical_skill_name(offer.name)
        rep = skill_meta.get(cname, {}).get("replaces")
        if rep and canonical_skill_name(rep) in selected_names:
            continue
        selected.append(offer)
        selected_names.add(cname)
        remaining -= offer.cost

    return PurchasePlan(
        selected=selected,
        total_cost=sum(o.cost for o in selected),
        remaining_sp=remaining,
        missing_core=missing_core,
        skipped_mutual_exclusion=skipped_me,
    )


# ---------------------------------------------------------------------------
# 3. Parent & Support Ranking (3+3+3 Blue Lineage Gate)
# ---------------------------------------------------------------------------
def rank_parents(
    parents: Iterable[ParentAsset],
    *,
    preferred_blue: StatKey = "power",
    wanted_whites: Iterable[str] = (),
    require_blue_nine: bool = True,
) -> list[tuple[ParentAsset, dict]]:
    """Filter and rank parents using strict 3+3+3 blue lineage verification."""
    wanted = {canonical_skill_name(w) for w in wanted_whites}
    scored: list[tuple[tuple, ParentAsset, dict]] = []
    for p in parents:
        if require_blue_nine and not p.is_verified_blue_nine:
            continue
        pref_stars = p.blue_stars_for(preferred_blue)
        white_best: dict[str, int] = {}
        for wf in p.white_factors:
            cname = canonical_skill_name(wf.name)
            if cname in wanted:
                white_best[cname] = max(white_best.get(cname, 0), wf.stars)
        distinct_whites = len(white_best)
        white_star_sum = sum(white_best.values())
        key = (pref_stars, distinct_whites, white_star_sum, p.red_total_stars)
        scored.append(
            (
                key,
                p,
                {
                    "verified_blue_9": p.is_verified_blue_nine,
                    "preferred_blue_stars": pref_stars,
                    "matched_white_count": distinct_whites,
                    "matched_white_stars": white_star_sum,
                    "matched_whites": white_best,
                },
            )
        )
    scored.sort(key=lambda item: item[0], reverse=True)
    return [(p, meta) for _, p, meta in scored]


def rank_supports(
    supports: Iterable[SupportAsset],
    *,
    required_type: str | None = None,
    min_level: int = 45,
) -> list[SupportAsset]:
    filtered = [
        s
        for s in supports
        if s.level >= min_level and (not required_type or s.card_type == required_type)
    ]
    return sorted(filtered, key=lambda s: (s.rarity == "SSR", s.limit_break, s.level), reverse=True)


# ---------------------------------------------------------------------------
# 4. LArc Career Action Scoring
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CareerState:
    turn: int
    stats: dict[str, int]
    energy: int  # 0-100
    mood: int    # 0-4
    skill_points: int = 0
    aptitude_points: int = 0


@dataclass(frozen=True)
class TrainingOption:
    key: str  # "speed" | "stamina" | "power" | "guts" | "wisdom" | "rest" | "out" | "race"
    label: str
    gains: dict[str, int] = field(default_factory=dict)
    failure: int = 0
    energy_delta: int = 0
    bond_gain: int = 0
    gauge_gain: int = 0
    aptitude_points: int = 0
    skill_points: int = 0


@dataclass(frozen=True)
class ActionScore:
    option: TrainingOption
    score: float
    reason: str


def evaluate_actions(
    state: CareerState,
    options: Iterable[TrainingOption],
    plan: RacePlan,
    *,
    max_failure: int = 15,
    stat_caps: dict[str, int] | None = None,
) -> list[ActionScore]:
    """Rank candidate LArc turn actions cleanly with milestone & cap awareness."""
    caps = stat_caps or {"speed": 1600, "stamina": 1600, "power": 1500, "guts": 1500, "wisdom": 1300}
    turns_left = max(1, 67 - state.turn)
    results: list[ActionScore] = []

    for opt in options:
        if opt.key in STAT_KEYS:
            if opt.failure > max_failure:
                results.append(ActionScore(opt, -100.0 - opt.failure, f"失败率 {opt.failure}% 超上限 {max_failure}%"))
                continue
            score = 0.0
            reasons: list[str] = []
            for stat in STAT_KEYS:
                gain = opt.gains.get(stat, 0)
                if gain <= 0:
                    continue
                cur = state.stats.get(stat, 0)
                cap = caps.get(stat, 1600)
                effective_gain = max(0, min(cur + gain, cap) - cur)
                target = plan.targets.get(stat, 1000)
                gap = max(0, target - cur)
                weight = 1.0 + min(1.5, gap / max(200.0, turns_left * 18.0))
                if cur >= target:
                    weight = 0.35
                for ms in plan.milestones:
                    if ms.stat == stat and ms.from_turn <= state.turn < ms.before_turn and cur < ms.target:
                        weight *= ms.bonus
                        reasons.append(f"{STAT_LABELS[stat]}阶段目标")
                score += effective_gain * weight

            score += opt.skill_points * 0.55
            score += opt.aptitude_points * 0.28
            score += opt.bond_gain * (6.5 if state.turn <= 24 else 1.8)
            score += opt.gauge_gain * 1.1
            if opt.energy_delta > 0 and state.energy <= 65:
                score += opt.energy_delta * 1.3
            score *= max(0.2, 1.0 - opt.failure * 0.018)
            if not reasons:
                reasons.append(f"综合收益 {round(score, 1)}（失败率 {opt.failure}%）")
            results.append(ActionScore(opt, round(score, 2), "；".join(reasons)))
        elif opt.key == "rest":
            rest_score = max(0.0, (68 - state.energy) * 2.4) if state.energy < 55 else 5.0
            results.append(ActionScore(opt, round(rest_score, 2), f"当前体力 {state.energy}%"))
        elif opt.key == "out":
            mood_need = (4 - state.mood) * 26.0
            out_score = mood_need + (15.0 if state.energy < 65 else 0.0)
            results.append(ActionScore(opt, round(out_score, 2), f"心情档位 {state.mood}/4"))
        else:
            race_score = 32.0 + opt.skill_points * 0.65
            results.append(ActionScore(opt, round(race_score, 2), opt.label))

    results.sort(key=lambda r: r.score, reverse=True)
    return results
