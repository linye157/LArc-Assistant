"""Read Jita's exported observations and make an offline copy of a saved preset."""
from __future__ import annotations

import argparse
import base64
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import time

from .android import AndroidWindow, _call, resolve_adb
from .career import preview_plan
from .data import DATA, ROOT, STATS, STAT_LABELS, STYLE, read_json, write_json
from .planner import State, fits_skill, skill_value
from .profiles import load_profile
from .vision import ReadError, parse_turn


LOG_DIR = "/sdcard/com.jita.smzz/logs"
SAVE = "/sdcard/smzz_save.json"
LOG_NAME = re.compile(r"\d{4}年\d{2}[年月]\d{2}日 \d{2}时\d{2}分\d{2}秒\.txt", re.ASCII)
MOODS = {"绝不调": 0, "不调": 1, "普通": 2, "好调": 3, "绝好调": 4}
STYLES = ("end", "late", "pace", "front")
DISTANCES = ("short", "mile", "middle", "long")
PRIORITY = "技能优先级"
ALIASES = {"良好场地○": "良场地○", "道恶○": "路况不佳○",
           "圆弧的艺术家": "圆弧艺术家", "先手必胜": "先发制人"}


@dataclass(frozen=True)
class Observation:
    clock: str
    state: State
    remaining: int
    choice: str | None

    def describe(self):
        s = self.state
        choice = STAT_LABELS[self.choice] if self.choice else "无标记"
        return (f"日志 {self.clock} · {s.date} · 体力 {s.energy} · "
                + "  ".join(f"{STAT_LABELS[k]} {s.stats[k]}" for k in STATS)
                + f" · 训练标记 {choice}（历史记录，非当前画面）")


def last_observation(text):
    """Read a contiguous record only. No inference from a previous completed block."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if "【训练】" in line]
    if not starts:
        raise ReadError("日志中没有训练记录")
    rows = lines[starts[-1]:starts[-1]+4]
    head = re.fullmatch(
        r"\[([0-9]{2}:[0-9]{2}:[0-9]{2})\]【训练】([0-9]{4})", rows[0])
    if not head or len(rows) != 4 or not all(row.startswith(rows[0][:10]) for row in rows):
        raise ReadError("最新训练记录不完整或时间不一致")
    clock, code = head.groups()
    status = re.fullmatch(r"回合([0-9]{1,2})，体力([0-9]{1,3})，(.+)", rows[1][10:])
    stats = re.fullmatch(r"总值：([0-9]{1,4}(?:，[0-9]{1,4}){4})", rows[2][10:])
    gains = rows[3][10:].removeprefix("加值：").split("，")
    if (not status or status[3] not in MOODS or not stats or not rows[3][10:].startswith("加值：")
            or len(gains) != 5 or not all(re.fullmatch(
                r"[0-9]{1,3}(?:\[[0-9.]+,[0-9.]+\])?(?:_[0-9]{1,3})?√?", g) for g in gains)):
        raise ReadError("最新训练记录字段缺失或格式未知")
    selected = [key for key, g in zip(STATS, gains) if g.endswith("√")]
    remaining = int(status[1])
    if code == "1000":
        turn = parse_turn("出道前", remaining)
    elif re.fullmatch(r"[123](?:0[1-9]|1[0-2])[12]", code):
        turn = parse_turn(f"第{code[0]}年{code[1:3]}月" + ("上半" if code[3] == "1" else "下半"))
    else:
        turn = None
    if turn is None or len(selected) > 1:
        raise ReadError("日志日期或训练标记不明确")
    state = State(turn, dict(zip(STATS, map(int, stats[1].split("，")))), int(status[2]), MOODS[status[3]])
    return Observation(clock, state, remaining, selected[0] if selected else None)


def read_observation(window):
    names = window._call("shell", "ls", "-t", LOG_DIR).decode("utf-8").splitlines()
    name = next((n for n in names if LOG_NAME.fullmatch(n)), None)
    if not name:
        raise ReadError("没有可读的姬塔训练日志")
    # Android shell splits spaces. Only a whitelisted date, never a free-form shell path.
    data = window._call("shell", "tail", "-c", "65536", f"'{LOG_DIR}/{name}'")
    return last_observation(data.decode("utf-8", "replace"))


def priorities(row):
    return row["data"]["uiData"][PRIORITY]


def read_presets(window):
    return parse_presets(window._call("exec-out", "cat", SAVE))


def ld_presets(adb, index):
    """Read the shared file only. ld.exe can truncate stdout or recode Unicode."""
    if type(index) is not int or not 0 <= index <= 999:
        raise ReadError("请填写雷电多开器的实例编号")
    exe = str(Path(resolve_adb(adb)).with_name("ld.exe"))
    args = ["-s", str(index)]
    digest = _call(exe, [*args, "sha256sum", SAVE]).split()
    if not digest or not re.fullmatch(rb"[0-9a-f]{64}", digest[0]):
        raise ReadError("无法读取此雷电实例的姬塔存档")
    for _ in range(5):
        encoded = _call(exe, [*args, "base64", "-w", "0", SAVE])
        try:
            raw = base64.b64decode(encoded.strip(), validate=True)
        except ValueError:
            continue
        if hashlib.sha256(raw).hexdigest().encode() == digest[0]:
            return parse_presets(raw)
    raise ReadError("雷电返回的存档不完整或已变化，请重新读取")


def parse_presets(raw):
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        raise ReadError("未找到姬塔存档")
    for row in rows:
        try:
            values = priorities(row)
            valid = (isinstance(row["info"], str) and isinstance(values, dict)
                     and all(re.fullmatch("[0-9]{5,9}", k) and isinstance(v, str)
                             and re.fullmatch("禁用|0|-?[1-4]", v) for k, v in values.items()))
        except (KeyError, TypeError):
            valid = False
        if not valid:
            raise ReadError("姬塔存档格式不兼容，未生成副本")
    return rows


@dataclass(frozen=True)
class SkillList:
    core: tuple[str, ...]
    extra: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()

    def checked(self, race, plan):
        ids = read_json(DATA / "jita-skills.json")
        inherited = {v for k, v in ids.items() if k.startswith("1")}
        catalog = {s["name"]: s for s in plan.skills}
        banned = {ALIASES.get(n, n) for n in self.deny}
        groups = [[], []]
        seen = set()
        for i, names in enumerate((self.core, self.extra)):
            for name in names:
                key = ALIASES.get(name, name)
                if key in banned or key in seen:
                    continue
                entry = catalog.get(name)
                if entry is None:
                    if i or name not in inherited:
                        raise ReadError(f"未在方案候选中找到「{name}」，额外继承固有请填入核心栏")
                elif not eligible(entry, race, plan.style):
                    raise ReadError(f"「{name}」条件不符或需人工核对")
                groups[i].append(name)
                seen.add(key)
        if not groups[0]:
            raise ReadError("禁用优先，过滤后请至少保留一项核心技能")
        return SkillList(tuple(groups[0]), tuple(groups[1]), self.deny)


def eligible(skill, race, style):
    return (fits_skill(skill, race, style) and not skill.get("requires_start_count")
            and not skill.get("requires"))


def list_path(profile):
    key = hashlib.sha256(profile.identity.encode()).hexdigest()
    return DATA / "local" / "jita" / f"{key}.local.json"


def save_list(profile, plan, skills):
    skills.checked(profile.race, plan)
    write_json(list_path(profile), {"profile": profile.identity, **asdict(skills)})


def suggested_list(profile, plan):
    """Draft only. Never overwrite exclusions in an existing saved list."""
    pool = [s for s in plan.skills if eligible(s, profile.race, profile.style)]
    core = [s["name"] for s in pool if s.get("required") or s["name"] in profile.evolutions]
    bases = {s.get("replaces") for s in pool if s["name"] in core}
    core.extend(s["name"] for s in pool if s["name"] in bases and s["name"] not in core)
    ranked = sorted(((skill_value(s, profile.race, profile.style), s["name"]) for s in pool
                     if s["name"] not in core), reverse=True)
    if not core and ranked:
        core.append(ranked.pop(0)[1])
    return SkillList(tuple(core), tuple(name for value, name in ranked if value >= 9))


def profile_list(profile, plan):
    path = list_path(profile)
    if path.exists():
        raw = read_json(path)
        keys = ("core", "extra", "deny")
        if (not isinstance(raw, dict) or raw.get("profile") != profile.identity
                or not all(isinstance(raw.get(k), list) and all(isinstance(n, str) and n.strip()
                           for n in raw[k]) for k in keys)):
            raise ReadError("姬塔名单损坏或方案版本不符")
        return SkillList(*(tuple(raw[k]) for k in keys))
    core = tuple(s["name"] for s in profile.skills
                 if (s.get("required") or s["name"] in profile.evolutions)
                 and eligible(s, profile.race, plan.style))
    return SkillList(core)


def recommend(rows, index, race, plan, skills=None):
    """Append a copy, retaining training/deck settings. Do not guess IDs or trigger counts."""
    if not 0 <= index < len(rows):
        raise ReadError("请选择要复制的存档")
    original = rows[index]
    copy = deepcopy(original)
    data = copy["data"]
    name = f"LArc {race.name} {STYLE[plan.style]}"
    if any(r["info"] == name for r in rows):
        raise ReadError("已有同名推荐配置，请勿重复导入")
    copy["info"] = name
    ids = read_json(DATA / "jita-skills.json")
    by_name = {name: key for key, name in ids.items()}
    # Fallback purchases may ignore the broad color filters. Mark the other IDs
    # actually present on this device as banned, including unrecognized entries.
    known = set(ids).union(*(priorities(row) for row in rows))
    result = dict.fromkeys(sorted(known), "禁用")
    enabled = []
    review = []
    if skills is not None:
        skills = skills.checked(race, plan)
        bases = {s.get("replaces") for s in plan.skills if s["name"] in skills.core}
        for label in skills.core + skills.extra:
            key = by_name.get(ALIASES.get(label, label))
            if not key:
                raise ReadError(f"「{label}」缺少姬塔 ID，无法导出完整名单")
            if key.startswith("1"):
                data["多选框_点继承大招"] = True
            result[key] = "1" if label in skills.core and label not in bases else "-1"
            enabled.append((label, result[key]))
    else:
        ranked = []
        for skill in plan.skills:
            if not fits_skill(skill, race, plan.style):
                continue
            label = skill["name"]
            key = by_name.get(ALIASES.get(label, label))
            if not key or not eligible(skill, race, plan.style):
                review.append(label)
                continue
            value = skill_value(skill, race, plan.style)
            if value > 0:
                ranked.append((value, key, label, skill.get("required", False)))
        for value, key, label, required in sorted(ranked, key=lambda x: (-x[0], x[1])):
            result[key] = "1" if required else "2" if value >= 12 else "-1" if value >= 9 else "-2"
            enabled.append((label, result[key]))
    if not enabled:
        raise ReadError("没有能核对 ID 且符合条件的技能")
    data["uiData"][PRIORITY] = result
    data["单选框_跑法技能"] = STYLES.index(plan.style)
    data["单选框_距离技能"] = data["单选框_距离技能2"] = DISTANCES.index(race.distance)
    return [*rows, copy], enabled, review


def export_copy(rows):
    folder = ROOT / "verification" / "jita" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / "smzz_save.json"
    write_json(path, rows)
    return path


def main():
    parser = argparse.ArgumentParser(description="只读查看姬塔日志和配置，不点击游戏，不修改模拟器")
    parser.add_argument("--adb")
    parser.add_argument("--serial")
    parser.add_argument("--ld-index", type=int, help="按雷电实例编号只读存档，无需 ADB 在线")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", action="store_true", help="监看新增训练记录，Ctrl+C 退出")
    modes.add_argument("--list", action="store_true", help="列出姬塔存档")
    modes.add_argument("--profile", type=Path, help="按现有赛事方案生成本地存档副本")
    parser.add_argument("--slot", type=int, help="复制第几个存档，从 1 开始")
    args = parser.parse_args()
    if bool(args.profile) != (args.slot is not None):
        parser.error("--profile 与 --slot 必须一起使用")
    if args.ld_index is not None and (args.serial or not (args.list or args.profile)):
        parser.error("--ld-index 仅可用于 --list 或 --profile，不与 --serial 同用")
    try:
        if args.list or args.profile:
            rows = (ld_presets(args.adb, args.ld_index) if args.ld_index is not None
                    else read_presets(AndroidWindow(args.adb, args.serial)))
            if args.list:
                for i, row in enumerate(rows, 1):
                    print(f"{i}. {row['info']} · {len(priorities(row))} 项")
                return
            profile = load_profile(args.profile)
            plan = preview_plan(profile.race, profile.style, profile)
            skills = profile_list(profile, plan) if list_path(profile).exists() else None
            output, allowed, review = recommend(rows, args.slot - 1, profile.race, plan, skills)
            print("推荐", "、".join(f"{name}({p})" for name, p in allowed))
            print("需人工核对", "、".join(review) or "无")
            print("本地副本", export_copy(output))
            return
        window = AndroidWindow(args.adb, args.serial)
        previous = None
        while True:
            try:
                message = read_observation(window).describe()
            except (ReadError, ValueError) as exc:
                if not args.watch:
                    raise
                message = str(exc)
            if message != previous:
                print(message, flush=True)
                previous = message
            if not args.watch:
                break
            time.sleep(2)
    except KeyboardInterrupt:
        return
    except (ReadError, OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
