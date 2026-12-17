"""Snapshot, verify and resume an in-career session from either interface."""
from __future__ import annotations

import base64
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from PIL import Image

from .career import Career, career_plan, read_career
from .data import ROOT, Race, normalized, read_json, write_json
from .planner import State
from .vision import HOME_PAGES, ReadError

RUNTIME_KEYS = ("_pending_turn", "_race_open", "_race_selected", "_representative_race",
                "_skill_purchase", "_skill_batch", "_skill_draft", "_settling_skills", "_learned_skills",
                "_pending_upgrade", "_aptitude_checked", "_skills_checked", "_evolution_pending")
DEFAULT_CHECKPOINT = ROOT / "verification" / "sessions" / "current.json"
EVOLUTION_STOPS = {"flow_skill_evolutions", "flow_skill_evolutions_confirm"}
POST_EVOLUTION = {"flow_evolution_animation", "flow_career_grade", "flow_factor_result", "flow_factor_confirm", "done"}


def deck_signature(career):
    def card_signature(card):
        title, name = normalized(card["title"]), normalized(card["name"])
        # Two reads of this exact title produced these OCR spellings on the same card.
        if title == "大地与我们的合奏" and name == "万赖筝鸣":
            name = "万籁争鸣"
        # The detail panel can return overlapping OCR tokens for this exact card title.
        if name == "第一红宝" and title in {"啊华华丽一族", "啊华丽一族了"}:
            title = "啊华丽一族"
        if title == "璨烂" and name in {"目日拉莫娜", "日日拉臭娜", "自白拉莫娜"}:
            name = "目白拉莫娜"
        if (name, title) in {("春乌拉拉", "乌拉拉的休息日"), ("春乌拉拉", "乌拉的休息日"),
                             ("春乌拉拉", "马拉拉的休息日"),
                             ("春乌拉", "乌的休息日"),
                             ("春乌拉荘", "乌荘的休息日"),
                             ("春乌拉荘", "乌拉的休息日"), ("春乌拉荘", "乌的休息日"),
                             ("春马拉拉", "乌荘的休息日")}:
            name, title = "春乌拉拉", "乌的休息日"
        return name, title, card["level"], card["source"]

    return (career.scenario, normalized(career.character), normalized(career.costume),
            tuple(map(card_signature, career.deck)))


def screen_signature(image):
    return base64.b64encode(image.convert("RGB").resize((24, 42), Image.Resampling.BILINEAR).tobytes()).decode("ascii")


def same_signature(signature, image, threshold=.12):
    previous = base64.b64decode(signature, validate=True)
    current = base64.b64decode(screen_signature(image))
    return len(previous) == len(current) and sum(abs(x-y) for x,y in zip(previous,current)) / (255*len(current)) <= threshold


def same_screen(reference, image, threshold=.12):
    return same_signature(screen_signature(reference), image, threshold)


class Session:
    def __init__(self, runner, style, checkpoint=DEFAULT_CHECKPOINT, *, profile=None, screenshots=False, recipe=None):
        self.runner, self.style, self.checkpoint = runner, style, Path(checkpoint)
        self.career = None
        self.directory = None
        self.track = True
        self.device = getattr(runner.window, "identity", None)
        self.profile = profile
        self.recipe = recipe
        self.profile_identity = profile.identity if profile else None
        self.screenshots = screenshots

    def _restore(self, saved, *, same_turn):
        self.directory = self.checkpoint.parent / saved["id"]
        # An interrupted handoff must not fall back to the entire skill catalog.
        if saved.get("skill_list") and not self.runner.core_skills:
            skills = saved["skill_list"]
            self.runner.core_skills = tuple(skills["core"])
            self.runner.extra_skills = tuple(skills["extra"])
            self.runner.extra_reserve = skills["reserve"]
        keys = RUNTIME_KEYS if same_turn else ("_learned_skills",)
        for key in keys:
            if key in saved.get("runtime", {}):
                value = saved["runtime"][key]
                setattr(self.runner, key, set(value) if key == "_learned_skills" else value)

    def prepare(self, resume=False, *, track=True, refresh_profile=False):
        self.track = track
        r = self.runner
        try:
            image, page = r._take(timeout=8)
        except ReadError as exc:
            if "未识别界面" in str(exc):
                raise ReadError("未识别到局内画面：请在雷电里手动进入凯旋门育成主界面再连接") from exc
            raise
        saved = read_json(self.checkpoint) if self.checkpoint.exists() else None
        restored = False
        previous_profile = saved.get("profile") if saved else None
        changed_profile = bool(resume and saved and previous_profile != self.profile_identity)
        if changed_profile:
            skill_runtime = ("_skill_batch", "_skill_draft", "_skill_purchase", "_settling_skills", "_learned_skills")
            if (not refresh_profile or not self.profile or not previous_profile
                    or previous_profile.partition(":")[0] != self.profile.id
                    or self.profile.targets != saved.get("targets")
                    or self.profile.training_bias != saved.get("training_bias", {})
                    or self.profile.evolutions != saved.get("evolutions", {})
                    or list(self.profile.training_milestones) != saved.get("training_milestones", [])
                    or any(saved.get("runtime", {}).get(key) for key in skill_runtime)):
                raise ReadError("续跑方案与断点不同；请使用原版本，或在尚未选技能时显式更新同一方案的资料")
        if page in HOME_PAGES:
            # Inspect the current deck again, even when a session is selected for resume.
            self.career = read_career(r, self.style)
            if self.recipe:
                self.recipe.verify_career(self.career)
            image, page = r._take(HOME_PAGES)
            current = r.vision.home(image, page)
            if resume and saved:
                prev = State(**saved["state"])
                old = Career(**saved["career"])
                if (saved["status"] == "completed" or saved.get("device") != self.device
                        or saved["style"] != self.style or Race(**saved["race"]) != r.race
                        or deck_signature(old) != deck_signature(self.career) or current.turn < prev.turn
                        or any(current.stats[key] < value - 40 for key, value in prev.stats.items())):
                    raise ReadError("当前编成、回合、设备或赛事与续跑档不符。请核对设置，或从主界面选连续养成开始新记录。")
                self._restore(saved, same_turn=(current.turn == prev.turn))
                current.aptitudes = prev.aptitudes.copy()
                restored = True
            r.state = current
        elif (resume or not track) and saved and saved["status"] != "completed":
            if (saved.get("device") != self.device or saved["style"] != self.style
                    or Race(**saved["race"]) != r.race):
                raise ReadError("当前设备或赛事与续跑档不符")
            after_manual_evolution = (saved["page"] in EVOLUTION_STOPS and saved["state"]["turn"] == 67
                                      and page in POST_EVOLUTION)
            planned = saved.get("runtime", {}).get("_race_open")
            race_after_loading = False
            if saved["page"] is None and page == "flow_race_lineup" and planned and planned["turn"] == saved["state"]["turn"]:
                title = r.vision.text(r.vision.ocr.scan(image, (.15, .018, .90, .065)))
                race_after_loading = normalized(title) in {normalized(x) for x in planned.get("aliases", ())}
            if saved["page"] is None and page == "flow_final_arc_intro" and planned and planned["turn"] == 67:
                title = r.vision.text(r.vision.ocr.scan(image, (.07, .62, .92, .78)))
                race_after_loading = "凯旋门奖" in normalized(title) and saved["state"]["turn"] == 67
            if (saved["page"] == "race" and page == "flow_represent_confirm"
                    and planned and planned.get("turn") == saved["state"]["turn"]
                    and saved.get("runtime", {}).get("_race_selected")
                    and not saved.get("runtime", {}).get("_representative_race")):
                race_after_loading = r.matches_race_details(image, planned)
            if not after_manual_evolution and not race_after_loading:
                if saved.get("signature") and saved["page"] == page:
                    matches = same_signature(saved["signature"], image)
                elif (saved.get("signature") and saved["page"] is None
                      and page.startswith("event_")
                      and saved.get("runtime", {}).get("_pending_turn") == saved["state"]["turn"]):
                    # A newly calibrated event may identify a previously unknown frame.
                    matches = same_signature(saved["signature"], image, threshold=.025)
                elif (saved.get("signature") and saved["page"] is None and page in {
                          "flow_race_rank", "flow_race_rank_other", "flow_final_arc_intro_gold"}
                      and planned and planned.get("turn") == saved["state"]["turn"]
                      and saved.get("runtime", {}).get("_race_selected")):
                    matches = same_signature(saved["signature"], image, threshold=.025)
                elif (saved.get("signature") and saved["page"] is None and page == "flow_race_rank"
                      and saved.get("runtime", {}).get("_representative_race")
                      and saved.get("runtime", {}).get("_pending_turn") == saved["state"]["turn"]):
                    matches = same_signature(saved["signature"], image, threshold=.025)
                elif saved.get("image"):
                    source = self.checkpoint.parent / saved["id"] / saved["image"]
                    if not source.is_file():
                        raise ReadError("旧断点的截图已清理；请回到育成主界面后核对续跑")
                    with Image.open(source) as screenshot:
                        previous = saved["page"] or r.vision.identify(screenshot)
                        matches = previous == page and same_screen(screenshot, image)
                else:
                    matches = False
                if not matches:
                    raise ReadError("中断画面和当前页面不一致；请回到育成主界面后核对续跑")
            self.career = Career(**saved["career"])
            if self.recipe:
                self.recipe.verify_career(self.career)
            r.state = State(**saved["state"])
            self._restore(saved, same_turn=True)
            if page == "skills" and r._settling_skills and not (r._skill_batch or r._skill_draft):
                r._skill_draft = self._recover_skill_draft()
            restored = True
        else:
            raise ReadError("请先在游戏内手动配队并进入育成主界面。已暂停的本局可选续跑。")
        r.plan = career_plan(self.career, r.race, r.scenario)
        if self.profile:
            r.plan = self.profile.apply(self.career, r.plan, r.vision.layout)
        if self.directory is None and track:
            key = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
            self.directory = self.checkpoint.parent / key
            self.directory.mkdir(parents=True)
        r.report("session", {"career": asdict(self.career), "race": asdict(r.race),
                             "targets": r.plan.targets, "restored": restored, "page": page,
                             "profile": self.profile_identity,
                             **({"previous_profile": previous_profile} if changed_profile and restored else {})})
        r.report("frame", image)
        r.report("state", asdict(r.state))
        return page

    def _recover_skill_draft(self):
        """Restore older checkpoints from the journal; the runner rechecks the live balance."""
        path = self.directory / "decisions.jsonl"
        if not path.is_file():
            return None
        draft = None
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                return None
            if row.get("observed_turn") != self.runner.state.turn:
                continue
            info = row["data"]
            if row["type"] == "skill_plan":
                draft = {"choices": info["selected"], "points_before": info["points"],
                         "remaining": info["points"], "picked": []}
            elif row["type"] == "decision" and info.get("kind") == "skill_bundle_submit":
                draft = None
            elif draft and row["type"] == "decision" and info.get("kind") == "skill_selection":
                costs = {entry["name"]: entry["cost"] for entry in draft["choices"]}
                name = info["skill"]
                if (name in draft["picked"] or costs.get(name) != info["cost"]
                        or draft["remaining"] - info["cost"] != info["points_after"]):
                    draft = None
                    continue
                draft["picked"].append(name)
                draft["remaining"] = info["points_after"]
        return draft if draft and draft["picked"] else None

    def record(self, tag, value):
        if not self.track or self.directory is None:
            return
        if tag == "evidence":
            if not self.screenshots:
                self.record("observation", {"page": value[0]})
                return
            page, image = value
            folder = self.directory / "evidence"
            folder.mkdir(exist_ok=True)
            timestamp = datetime.now().strftime("%H%M%S-%f")
            file = folder / f"{page}-{timestamp}.png"
            image.save(file)
            self.record("observation", {"page": page, "image": f"evidence/{file.name}"})
            return
        if tag in {"state", "status", "finish"}:
            write_json(self.directory / "progress.json", {"type": tag, "data": value,
                       "observed_turn": self.runner.state.turn if self.runner.state else None})
        if tag in {"session", "state", "candidates", "decision", "verified", "skill_plan", "finish", "observation", "status", "transition"}:
            with (self.directory / "decisions.jsonl").open("a", encoding="utf-8") as trace:
                trace.write(json.dumps({"type": tag,
                                        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                                        "observed_turn": self.runner.state.turn if self.runner.state else None,
                                        "data": value}, ensure_ascii=False) + "\n")

    def save(self, status="paused"):
        r = self.runner
        if not self.track or self.directory is None or not r.state or not self.career:
            return
        page = image_name = signature = None
        try:
            image = r.window.capture()
            if self.screenshots:
                image_name = "last-frame.png"
                image.save(self.directory / image_name)
            signature = screen_signature(image)
            page = r.vision.identify(image)
            if page in HOME_PAGES:
                r.state = r.vision.home(image, page, r.state)
        except (ReadError, OSError):
            pass
        snapshot = {"id": self.directory.name, "status": status, "device": self.device,
                    "page": page, "image": image_name, "signature": signature, "style": self.style,
                    "profile": self.profile_identity,
                    "race": asdict(r.race), "career": asdict(self.career), "state": asdict(r.state),
                    "training_bias": r.plan.training_bias,
                    "training_milestones": list(r.plan.training_milestones),
                    "evolutions": r.plan.evolutions,
                    "targets": r.plan.targets,
                    "runtime": {key: sorted(value) if isinstance(value, set) else value
                                for key in RUNTIME_KEYS if (value := getattr(r, key, None)) is not None}}
        if r.core_skills:
            snapshot["skill_list"] = {"core": r.core_skills, "extra": r.extra_skills,
                                      "reserve": r.extra_reserve}
        write_json(self.directory / "checkpoint.json", snapshot)
        write_json(self.checkpoint, snapshot)
        write_json(self.directory / "career.json", snapshot["career"])
        write_json(self.directory / "state.json", snapshot["state"])
        write_json(self.directory / "context.json", {"race": r.race.id, "conditions": snapshot["race"], "targets": snapshot["targets"]})
        write_json(self.directory / "result.json", {"status": status, "page": page})
        from .export_run import build
        write_json(self.directory / "career-decisions.json", build(self.directory))
