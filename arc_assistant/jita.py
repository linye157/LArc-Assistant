"""Read Jita's exported observations and make an offline copy of a saved preset."""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import time

from .android import AndroidWindow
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
    rows = json.loads(window._call("exec-out", "cat", SAVE))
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


def recommend(rows, index, race, plan):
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
    ranked = []
    review = []
    for skill in plan.skills:
        if not fits_skill(skill, race, plan.style):
            continue
        label = skill["name"]
        key = by_name.get(ALIASES.get(label, label))
        if (not key or skill.get("requires_start_count") or skill.get("requires")
                or skill.get("manual_review")):
            review.append(label)
            continue
        value = skill_value(skill, race, plan.style)
        if value > 0:
            ranked.append((value, key, label, skill.get("required", False)))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    if not ranked:
        raise ReadError("没有能核对 ID 且符合条件的技能")
    for value, key, _, required in ranked:
        # Jita help: 1 precedes 2; negative priorities defer to settlement.
        result[key] = "1" if required else "2" if value >= 12 else "-1" if value >= 9 else "-2"
    data["uiData"][PRIORITY] = result
    data["单选框_跑法技能"] = STYLES.index(plan.style)
    data["单选框_距离技能"] = data["单选框_距离技能2"] = DISTANCES.index(race.distance)
    enabled = [(label, result[key]) for _, key, label, _ in ranked]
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", action="store_true", help="监看新增训练记录，Ctrl+C 退出")
    modes.add_argument("--list", action="store_true", help="列出姬塔存档")
    modes.add_argument("--profile", type=Path, help="按现有赛事方案生成本地存档副本")
    parser.add_argument("--slot", type=int, help="复制第几个存档，从 1 开始")
    args = parser.parse_args()
    if bool(args.profile) != (args.slot is not None):
        parser.error("--profile 与 --slot 必须一起使用")
    try:
        window = AndroidWindow(args.adb, args.serial)
        if args.list or args.profile:
            rows = read_presets(window)
            if args.list:
                for i, row in enumerate(rows, 1):
                    print(f"{i}. {row['info']} · {len(priorities(row))} 项")
                return
            profile = load_profile(args.profile)
            plan = preview_plan(profile.race, profile.style, profile)
            output, allowed, review = recommend(rows, args.slot - 1, profile.race, plan)
            print("推荐", "、".join(f"{name}({p})" for name, p in allowed))
            print("需人工核对", "、".join(review) or "无")
            print("本地副本", export_copy(output))
            return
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
