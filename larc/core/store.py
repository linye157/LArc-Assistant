"""Unified private workspace storage under `local/` (gitignored) with legacy v1 migration."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

from .catalog import DATA_DIR, PROJECT_ROOT
from .models import (
    AccountBox,
    CareerConfig,
    DailyConfig,
    EventRule,
    EvolutionRule,
    RaceCondition,
    RacePlan,
    SkillPolicy,
    TrainingMilestone,
)


def _safe_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "-", raw.strip()).strip("-")
    return cleaned or "plan"


class LocalWorkspaceStore:
    """Single source of truth for all private user configs under `local/`."""

    def __init__(self, root: Path | None = None, *, legacy_data_dir: Path = DATA_DIR) -> None:
        self.root = root or (PROJECT_ROOT / "local")
        self.plans_dir = self.root / "plans"
        self.runs_dir = self.root / "runs"
        self.account_path = self.root / "account.local.json"
        self.daily_path = self.root / "daily.local.json"
        self.career_path = self.root / "career.local.json"
        self.legacy_data_dir = legacy_data_dir
        self.root.mkdir(parents=True, exist_ok=True)
        self.plans_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _write_json(path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    # --- Account Box ---
    def load_account(self) -> AccountBox:
        if self.account_path.exists():
            return AccountBox.model_validate_json(self.account_path.read_text(encoding="utf-8"))
        return AccountBox()

    def save_account(self, account: AccountBox) -> AccountBox:
        self._write_json(self.account_path, account.model_dump(mode="json"))
        return account

    # --- Daily & Career Config ---
    def load_daily_config(self) -> DailyConfig:
        if self.daily_path.exists():
            return DailyConfig.model_validate_json(self.daily_path.read_text(encoding="utf-8"))
        return DailyConfig()

    def save_daily_config(self, cfg: DailyConfig) -> DailyConfig:
        self._write_json(self.daily_path, cfg.model_dump(mode="json"))
        return cfg

    def load_career_config(self) -> CareerConfig:
        if self.career_path.exists():
            return CareerConfig.model_validate_json(self.career_path.read_text(encoding="utf-8"))
        return CareerConfig()

    def save_career_config(self, cfg: CareerConfig) -> CareerConfig:
        self._write_json(self.career_path, cfg.model_dump(mode="json"))
        return cfg

    # --- Race Plans ---
    def list_plans(self) -> list[RacePlan]:
        plans: list[RacePlan] = []
        for file in sorted(self.plans_dir.glob("*.local.json")):
            try:
                plans.append(RacePlan.model_validate_json(file.read_text(encoding="utf-8")))
            except Exception:
                continue
        return plans

    def get_plan(self, plan_id: str) -> RacePlan | None:
        path = self.plans_dir / f"{_safe_id(plan_id)}.local.json"
        if not path.exists():
            return None
        return RacePlan.model_validate_json(path.read_text(encoding="utf-8"))

    def save_plan(self, plan: RacePlan) -> RacePlan:
        plan.id = _safe_id(plan.id)
        path = self.plans_dir / f"{plan.id}.local.json"
        self._write_json(path, plan.model_dump(mode="json"))
        return plan

    def delete_plan(self, plan_id: str) -> bool:
        path = self.plans_dir / f"{_safe_id(plan_id)}.local.json"
        if path.exists():
            path.unlink()
            return True
        return False

    # --- Legacy v1 migration ---
    def migrate_legacy_profiles(self) -> list[str]:
        """Import legacy `data/profiles/*.json` and `data/local/jita/*.local.json` non-destructively."""
        imported: list[str] = []
        profiles_dir = self.legacy_data_dir / "profiles"
        if not profiles_dir.exists():
            return imported

        # Load legacy saved jita skill lists indexed by profile identity hash
        jita_lists: dict[str, dict] = {}
        jita_dir = self.legacy_data_dir / "local" / "jita"
        if jita_dir.exists():
            for jf in jita_dir.glob("*.local.json"):
                try:
                    jdata = json.loads(jf.read_text(encoding="utf-8"))
                    if isinstance(jdata, dict) and jdata.get("profile"):
                        jita_lists[str(jdata["profile"])] = jdata
                except Exception:
                    continue

        for file in sorted(profiles_dir.glob("*.json")):
            try:
                raw = json.loads(file.read_text(encoding="utf-8"))
                pid = _safe_id(str(raw.get("id") or file.stem.replace(".local", "")))
                if self.get_plan(pid) is not None:
                    continue
                race_raw = raw.get("race") or {}
                race = RaceCondition(
                    id=str(race_raw.get("id") or pid),
                    name=str(race_raw.get("name") or pid),
                    course=str(race_raw.get("course") or ""),
                    meters=int(race_raw.get("meters") or 2400),
                    surface=race_raw.get("surface", "turf"),
                    turn=str(race_raw.get("turn") or ""),
                    season=str(race_raw.get("season") or ""),
                    weather=str(race_raw.get("weather") or ""),
                    ground=str(race_raw.get("ground") or ""),
                    stamina_adjustment=int(race_raw.get("stamina_adjustment") or 0),
                    aliases=list(race_raw.get("aliases") or []),
                    source=str(race_raw.get("source") or ""),
                )
                skills = list(raw.get("skills") or [])
                evos = [
                    EvolutionRule(base=e["base"], name=e["name"], source=e.get("source", ""))
                    for e in (raw.get("evolutions") or [])
                    if isinstance(e, dict) and e.get("base") and e.get("name")
                ]
                core = [s["name"] for s in skills if s.get("required") or any(e.base == s["name"] for e in evos)]
                fallback = [s["replaces"] for s in skills if s["name"] in core and s.get("replaces")]
                extra = [s["name"] for s in skills if s["name"] not in core and s["name"] not in fallback]
                deny: list[str] = []

                # Merge any saved v1 Jita skill list matching this profile
                legacy_rev = sha256(file.read_bytes()).hexdigest()[:12]
                legacy_identity = f"{raw.get('id', pid)}@{legacy_rev}"
                if legacy_identity in jita_lists:
                    jl = jita_lists[legacy_identity]
                    core = list(jl.get("core") or core)
                    extra = list(jl.get("extra") or extra)
                    deny = list(jl.get("deny") or deny)

                milestones = [
                    TrainingMilestone(
                        stat=m["stat"],
                        target=int(m["target"]),
                        before_turn=int(m["before_turn"]),
                        from_turn=int(m.get("from_turn", 1)),
                        bonus=float(m.get("bonus", 2.0)),
                    )
                    for m in (raw.get("training_milestones") or [])
                    if isinstance(m, dict)
                ]
                events = [
                    EventRule(
                        titles=list(ev.get("titles") or []),
                        options=list(ev.get("options") or []),
                        cards=list(ev.get("cards") or []),
                        note=str(ev.get("note") or ""),
                        source=str(ev.get("source") or ""),
                    )
                    for ev in (raw.get("events") or [])
                    if isinstance(ev, dict) and ev.get("titles")
                ]
                plan = RacePlan(
                    id=pid,
                    title=f"{race.name} · {raw.get('character', '')}" + (f"({raw.get('costume')})" if raw.get("costume") else ""),
                    scenario=str(raw.get("scenario") or "larc"),
                    character=str(raw.get("character") or "未指定"),
                    costume=str(raw.get("costume") or ""),
                    style=raw.get("style", "pace"),
                    race=race,
                    targets=dict(raw.get("targets") or {}),
                    target_basis=str(raw.get("target_basis") or ""),
                    milestones=milestones,
                    skill_policy=SkillPolicy(core=core, fallback=fallback, extra=extra, deny=deny, evolutions=evos),
                    custom_skills=skills,
                    events=events,
                    sources=list(raw.get("sources") or []),
                )
                self.save_plan(plan)
                imported.append(pid)
            except Exception:
                continue
        return imported
