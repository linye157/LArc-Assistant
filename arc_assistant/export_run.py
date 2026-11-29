"""Export one run to a structured JSON dataset without inventing missing decisions."""
from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

from .data import ROOT, read_json, write_json

ACTION = re.compile(r"第([1-3])年 (\d+)月([前后])半 · (.+?) · (.+)")
EVENT = re.compile(r"事件 (.+?) · (.+)")
UPGRADE = re.compile(r"(.+?) · (.+?) Lv\.(\d+)")


def history(rows, max_turn):
    last_turn = None
    for source, text in rows:
        if text.startswith(("state: {", "STATE {")):
            state = ast.literal_eval(text[text.index("{"):])
            last_turn = state["turn"]
            if last_turn <= max_turn:
                yield {"type": "state", "observed_turn": last_turn, "source": source, "data": state}
            continue
        data = None
        turn = last_turn
        if m := ACTION.fullmatch(text):
            year, month, half, label, reason = m.groups()
            turn = (int(year) - 1) * 24 + (int(month) - 1) * 2 + (1 if half == "前" else 2)
            data = {"kind": "turn_action", "action": {"label": label}, "reason": reason}
        elif m := EVENT.fullmatch(text):
            title, choice = m.groups()
            data = {"kind": "event", "title": title, "choice_text": choice}
            if option := re.match(r"选择 (\d+)：(.+)", choice):
                data.update(chosen_option=int(option[1]), effect_text=option[2])
        elif m := UPGRADE.fullmatch(text):
            data = {"kind": "aptitude_upgrade", "aptitude_label": m[2], "level": int(m[3]), "reason": m[1]}
        elif text.startswith("剧本目标赛事："):
            data = {"kind": "race_entry", "race": text.split("：", 1)[1]}
        elif m := re.fullmatch(r"为下个剧本目标补足粉丝：(.+?)（还差 (\d+)）", text):
            data = {"kind": "race_entry", "race": m[1], "fans_needed": int(m[2])}
        elif m := re.fullmatch(r"提交学习(.+?)（(\d+) 技能点）", text):
            data = {"kind": "skill_purchase", "skill": m[1], "cost": int(m[2])}
        elif text.startswith("已核实学习"):
            data = {"kind": "skill_verified", "skill": text.removeprefix("已核实学习")}
        elif text == "确认参加代表交流赛":
            data = {"kind": "race_flow", "action": text, "note": "这是公用按钮日志，赛事名称见相邻记录"}
        if data and (turn is None or turn <= max_turn):
            yield {"type": "logged_choice", "observed_turn": turn, "source": source, "data": data}


def build(directory):
    live_path = directory / "decisions.jsonl"
    live = ([json.loads(line) for line in live_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if live_path.exists() else [])
    first_live = min((r["observed_turn"] for r in live if r["type"] == "state"), default=68)
    early_path = directory / "early-console.json"
    manual_path = directory / "reviewed-history.json"
    early = (history(((f"early-console:{x['transcript_line']}:{x.get('output_part', 1)}:{x['output_line']}", x["text"])
                      for x in read_json(early_path)), 28) if early_path.exists() else [])
    manual = read_json(manual_path) if manual_path.exists() else []
    log = directory / "run.log"
    logs = ((f"run.log:{i}", text.removeprefix("log: ")) for i, text in
            enumerate(log.read_text(encoding="utf-8").splitlines() if log.exists() else [], 1))
    records = [*manual, *early, *history(logs, first_live - 1), *live]
    turns = []
    for turn in range(1, 68):
        indexes = [i for i, r in enumerate(records) if r["observed_turn"] == turn]
        usable = [records[i] for i in indexes]
        state_ids = [i for i in indexes if records[i]["type"] == "state"]
        action_ids = [i for i in indexes if records[i]["data"].get("kind") in {"turn_action", "race_entry"}]
        # A mandatory race can enter from a scenario-specific confirmation, skipping the race list.
        if not action_ids:
            action_ids = [i for i in indexes if records[i]["data"].get("kind") == "race_flow"
                          and records[i]["data"].get("race")]
        turns.append({"turn": turn, "records": indexes, "state_first": state_ids[0] if state_ids else None,
                      "state_last": state_ids[-1] if state_ids else None, "primary_action_records": action_ids,
                      "turn_action_recorded": bool(action_ids),
                      "candidate_set_recorded": any(r["type"] == "candidates" for r in usable)})
    for current, next_turn in zip(turns, turns[1:]):
        current["next_turn_state"] = next_turn["state_first"]
    selection = directory / "skill-selection.json"
    final = directory / "final-summary.json"
    return {"schema_version": 1, "final_summary": read_json(final) if final.exists() else None,
            "skill_selection": read_json(selection) if selection.exists() else None,
            "career": read_json(directory / "career.json"),
            "context": read_json(directory / "context.json"), "result": read_json(directory / "result.json"),
            "last_home_state": read_json(directory / "state.json"), "first_structured_turn": first_live,
            "notes": ["records 及 turns 中的索引从 0 开始。observed_turn 是决策前最近读到的回合；回合间事件可能显示下一回合。",
                      "旧日志保留原值（包括 OCR 误读），logged_choice 只证明当时记录了意图，不证明点击或结果。",
                      "decision 表示输入已发送；用后续 state、finish 或截图验证结果。候选五维、失败率等为当时识别值。",
                      "历史未记录的候选和选择不推断。相同回合的重复日志保留以反映重试。"],
            "turns": turns, "records": records}


def main():
    parser = argparse.ArgumentParser(description="汇总实机养成的历史与结构化选择")
    parser.add_argument("--output", type=Path, default=ROOT / "verification" / "live")
    args = parser.parse_args()
    path = args.output / "career-decisions.json"
    write_json(path, build(args.output))
    print(path)


if __name__ == "__main__":
    main()
