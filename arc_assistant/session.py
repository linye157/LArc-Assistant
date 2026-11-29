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
                "_skill_purchase", "_skill_batch", "_settling_skills", "_learned_skills",
                "_pending_upgrade", "_aptitude_checked", "_skills_checked")
DEFAULT_CHECKPOINT = ROOT / "verification" / "sessions" / "current.json"
EVOLUTION_STOPS = {"flow_skill_evolutions", "flow_skill_evolutions_confirm"}
POST_EVOLUTION = {"flow_evolution_animation", "flow_career_grade", "flow_factor_result", "flow_factor_confirm", "done"}


def deck_signature(career):
    return (career.scenario, normalized(career.character), normalized(career.costume), tuple(
        (normalized(card['name']), normalized(card['title']), card['level'], card['source'])
        for card in career.deck))


def screen_signature(image):
    return base64.b64encode(image.convert("RGB").resize((24, 42), Image.Resampling.BILINEAR).tobytes()).decode("ascii")


def same_signature(signature, image, threshold=.12):
    previous = base64.b64decode(signature, validate=True)
    current = base64.b64decode(screen_signature(image))
    return len(previous) == len(current) and sum(abs(x-y) for x,y in zip(previous,current)) / (255*len(current)) <= threshold


def same_screen(reference, image, threshold=.12):
    return same_signature(screen_signature(reference), image, threshold)


class Session:
    def __init__(self, runner, style, checkpoint=DEFAULT_CHECKPOINT, *, profile=None, screenshots=False):
        self.runner, self.style, self.checkpoint = runner, style, Path(checkpoint)
        self.career = None
        self.directory = None
        self.track = True
        self.device = getattr(runner.window, "identity", None)
        self.profile = profile
        self.profile_identity = profile.identity if profile else None
        self.screenshots = screenshots

    def _restore(self, saved, *, same_turn):
        self.directory = self.checkpoint.parent / saved["id"]
        keys = RUNTIME_KEYS if same_turn else ("_learned_skills",)
        for key in keys:
            if key in saved.get("runtime", {}):
                value = saved["runtime"][key]
                setattr(self.runner, key, set(value) if key == "_learned_skills" else value)

    def prepare(self, resume=False, *, track=True):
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
        if resume and saved and saved.get("profile") != self.profile_identity:
            raise ReadError("续跑方案与断点不同；请使用同一个方案版本继续")
        if page in HOME_PAGES:
            # Inspect the current deck again, even when a session is selected for resume.
            self.career = read_career(r, self.style)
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
            if not after_manual_evolution and not race_after_loading:
                if saved.get("signature") and saved["page"] == page:
                    matches = same_signature(saved["signature"], image)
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
            r.state = State(**saved["state"])
            self._restore(saved, same_turn=True)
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
                             "targets": r.plan.targets, "restored": restored, "page": page})
        r.report("frame", image)
        r.report("state", asdict(r.state))
        return page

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
        if tag in {"session", "state", "candidates", "decision", "verified", "skill_plan", "finish", "observation", "status"}:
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
                    "targets": r.plan.targets,
                    "runtime": {key: sorted(value) if isinstance(value, set) else value
                                for key in RUNTIME_KEYS if (value := getattr(r, key, None)) is not None}}
        write_json(self.directory / "checkpoint.json", snapshot)
        write_json(self.checkpoint, snapshot)
        write_json(self.directory / "career.json", snapshot["career"])
        write_json(self.directory / "state.json", snapshot["state"])
        write_json(self.directory / "context.json", {"race": r.race.id, "conditions": snapshot["race"], "targets": snapshot["targets"]})
        write_json(self.directory / "result.json", {"status": status, "page": page})
        from .export_run import build
        write_json(self.directory / "career-decisions.json", build(self.directory))
