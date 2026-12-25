"""Unified Pydantic v2 domain models for Account Box, Race Plans, Skill Policy, and Tasks."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Literal

from pydantic import BaseModel, Field, field_validator


StatKey = Literal["speed", "stamina", "power", "guts", "wisdom"]
StyleKey = Literal["front", "pace", "late", "end"]
DistanceKey = Literal["short", "mile", "middle", "long"]
SurfaceKey = Literal["turf", "dirt"]

STAT_KEYS: tuple[StatKey, ...] = ("speed", "stamina", "power", "guts", "wisdom")
STAT_LABELS: dict[str, str] = {
    "speed": "速度",
    "stamina": "耐力",
    "power": "力量",
    "guts": "毅力",
    "wisdom": "智力",
}
STYLE_LABELS: dict[str, str] = {
    "front": "领跑",
    "pace": "前列",
    "late": "居中",
    "end": "后追",
}
DISTANCE_LABELS: dict[str, str] = {
    "short": "短距离",
    "mile": "英里",
    "middle": "中距离",
    "long": "长距离",
}


class BlueSlot(BaseModel):
    stat: StatKey
    stars: int = Field(ge=1, le=3)


class WhiteFactor(BaseModel):
    name: str
    stars: int = Field(ge=1, le=3)


class TraineeAsset(BaseModel):
    name: str
    costume: str = ""
    stars: int = Field(default=3, ge=1, le=5)
    awakening: int = Field(default=5, ge=1, le=5)
    owned: bool = True
    unlock_shards_missing: int = Field(default=0, ge=0)
    aptitudes: dict[str, str] = Field(default_factory=dict)
    notes: str = ""


class SupportAsset(BaseModel):
    name: str
    card_type: Literal["speed", "stamina", "power", "guts", "wisdom", "friend", "group"] = "speed"
    rarity: Literal["SSR", "SR", "R"] = "SSR"
    level: int = Field(default=50, ge=1, le=50)
    limit_break: int = Field(default=4, ge=0, le=4)
    owned: bool = True
    notes: str = ""


class ParentAsset(BaseModel):
    name: str
    costume: str = ""
    slot: Literal["own", "borrow"] = "own"
    red_trait: str = ""
    red_stars: int = Field(default=3, ge=0, le=9)
    red_total_stars: int = Field(default=3, ge=0, le=9)
    unique_skill: str = ""
    blue_lineage: list[BlueSlot] = Field(default_factory=list)
    white_factors: list[WhiteFactor] = Field(default_factory=list)
    trainer_id: str = ""
    verified: bool = False
    notes: str = ""

    @property
    def is_verified_blue_nine(self) -> bool:
        return len(self.blue_lineage) == 3 and all(s.stars == 3 for s in self.blue_lineage)

    def blue_stars_for(self, stat: StatKey) -> int:
        return sum(s.stars for s in self.blue_lineage if s.stat == stat)


class FriendRental(BaseModel):
    label: str
    trainer_id: str = ""
    support_name: str = ""
    support_level: int = Field(default=50, ge=1, le=50)
    parent_summary: str = ""
    verified_date: str = ""
    notes: str = ""


class AccountBox(BaseModel):
    """Unified personal account inventory stored locally in `local/account.local.json`."""

    nickname: str = "我的账号"
    server: str = "简中服"
    trainees: list[TraineeAsset] = Field(default_factory=list)
    supports: list[SupportAsset] = Field(default_factory=list)
    parents: list[ParentAsset] = Field(default_factory=list)
    friends: list[FriendRental] = Field(default_factory=list)
    notes: str = ""


class RaceCondition(BaseModel):
    id: str
    name: str
    course: str = ""
    meters: int = Field(ge=1000, le=3600)
    surface: SurfaceKey = "turf"
    turn: str = ""
    season: str = ""
    weather: str = ""
    ground: str = ""
    stamina_adjustment: int = 0
    aliases: list[str] = Field(default_factory=list)
    source: str = ""

    @property
    def distance(self) -> DistanceKey:
        if self.meters <= 1400:
            return "short"
        if self.meters <= 1800:
            return "mile"
        if self.meters <= 2400:
            return "middle"
        return "long"

    @property
    def is_standard_distance(self) -> bool:
        return self.meters % 400 == 0


class TrainingMilestone(BaseModel):
    stat: StatKey
    target: int = Field(ge=100, le=2000)
    before_turn: int = Field(ge=1, le=67)
    from_turn: int = Field(default=1, ge=1, le=67)
    bonus: float = Field(default=2.0, ge=0.1, le=10.0)


class EventRule(BaseModel):
    titles: list[str]
    options: list[str] = Field(default_factory=list)
    cards: list[str] = Field(default_factory=list)
    note: str = ""
    source: str = ""


class EvolutionRule(BaseModel):
    base: str
    name: str
    source: str = ""


class SkillPolicy(BaseModel):
    """Clean, visual skill policy replacing raw numeric priority spreadsheets."""

    core: list[str] = Field(default_factory=list)       # Must-buy priority order
    fallback: list[str] = Field(default_factory=list)   # Lower-tier white backups if gold missed
    extra: list[str] = Field(default_factory=list)      # Optional surplus-SP skills
    deny: list[str] = Field(default_factory=list)       # Explicitly forbidden skills
    reserve_sp: int = Field(default=450, ge=0, le=2000)
    buy_inherited_uniques: bool = True
    evolutions: list[EvolutionRule] = Field(default_factory=list)


class BuildRecipe(BaseModel):
    own_parent: str = ""
    borrow_parent: str = ""
    deck: list[str] = Field(default_factory=list)
    borrow_support: str = ""
    preferred_blue: StatKey = "power"
    wanted_white_skills: list[str] = Field(default_factory=list)
    notes: str = ""


class RacePlan(BaseModel):
    """Unified Competition Plan + Runtime Profile + Skill Policy."""

    id: str
    title: str
    scenario: str = "larc"
    character: str
    costume: str = ""
    style: StyleKey = "pace"
    race: RaceCondition
    targets: dict[StatKey, int] = Field(
        default_factory=lambda: {"speed": 1600, "stamina": 700, "power": 1200, "guts": 1000, "wisdom": 1100}
    )
    target_basis: str = ""
    milestones: list[TrainingMilestone] = Field(default_factory=list)
    skill_policy: SkillPolicy = Field(default_factory=SkillPolicy)
    custom_skills: list[dict] = Field(default_factory=list)
    events: list[EventRule] = Field(default_factory=list)
    recipe: BuildRecipe = Field(default_factory=BuildRecipe)
    sources: list[str] = Field(default_factory=list)
    notes: str = ""

    @field_validator("targets")
    @classmethod
    def _validate_targets(cls, value: dict[StatKey, int]) -> dict[StatKey, int]:
        for key in STAT_KEYS:
            value.setdefault(key, 1000)
        return value

    @property
    def revision(self) -> str:
        raw = json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True).encode("utf-8")
        return sha256(raw).hexdigest()[:10]


class LegendCandidate(BaseModel):
    index: int
    point: tuple[int, int]
    distance_grade: str
    surface_grade: str = "?"
    rating: int = 0
    name: str = ""


class DailyConfig(BaseModel):
    run_daily_race: bool = True
    daily_cup: Literal["jupiter", "moonlight"] = "jupiter"
    run_daily_legend: bool = True
    legend_target_mode: Literal["unlock_first", "prefer_hishi", "manual"] = "unlock_first"
    legend_manual_name: str = ""
    legend_require_distance_grade: Literal["S", "A"] = "A"
    run_limited_legend: bool = False
    run_limited_cup: bool = False
    limited_skip_completed: bool = True
    limited_max_visits: int = Field(default=3, ge=1, le=8)
    run_team_trials: bool = False
    claim_rewards: bool = True


class CareerConfig(BaseModel):
    plan_id: str = ""
    max_failure: int = Field(default=15, ge=0, le=40)
    review_skills: bool = True
    until_turn: int | None = Field(default=None, ge=1, le=67)
    capture_backend: Literal["printwindow", "bitblt", "adb_raw"] = "printwindow"
    input_backend: Literal["win32_msg", "adb_pipe"] = "win32_msg"
