from __future__ import annotations

import re
import unicodedata

from .data import STAT_LABELS, normalized
from .planner import Action, fits_skill, score_actions, skill_value
from .vision import ReadError, _skill_text, pixel_box


def event_sections(image, box, ocr):
    """Read section headings and text under each visible green heading."""
    left, top, right, bottom = pixel_box(image, box)
    bands = []
    for y in range(top, bottom):
        r, g, b = image.getpixel((left + 6, y))[:3]
        if g >= 140 and g - r >= 39 and g - b >= 58 and b <= 112:
            if not bands or y > bands[-1][1] + 1:
                bands.append([y, y])
            else:
                bands[-1][1] = y
    bands = [band for band in bands if band[1] - band[0] >= 14]
    w, h = image.size

    def lines(x1, y1, x2, y2):
        if y2 - y1 < 10:
            return ""
        return " ".join(hit.text for hit in ocr.scan(image, (x1/w, y1/h, x2/w, y2/h)) if hit.confidence >= .72)

    return [(lines(left + 8, y1, right - 12, y2 + 1),
             lines(left, y2 + 1, right, bands[i+1][0] if i+1 < len(bands) else bottom))
            for i, (y1, y2) in enumerate(bands)]


def validate_event_sections(sections, expected):
    """Require a complete set of distinguishable options before evaluating any."""
    headings = [normalized(title) for title, _ in sections]
    if (len(sections) != expected or not all(headings) or len(set(headings)) != expected
            or not all(effect.strip() for _, effect in sections)):
        raise ReadError(f"选项效果未完整显示 {expected} 组结果")
    return sections


def effect_signature(raw):
    """Compare scroll readings without losing signs, decimal points, or branch boundaries."""
    return "".join(unicodedata.normalize("NFKC", raw).replace("−", "-").split())


def select_event_effect(effects, state, plan, scenario, race):
    choices = []

    def score(raw, idx):
        text = effect_signature(raw)
        if not text or re.search(r"随机|大成功|失败|条件|连续事件|结束事件|变为|连续事件终止", text):
            raise ReadError("事件有需单独核对的效果")
        values = {}
        labels = {**STAT_LABELS, "energy": "体力", "skill_points": "技能点(?:数)?",
                  "mood": "干劲", "bond": "友情槽", "aptitude_points": "适应点(?:数)?"}
        for key, label in labels.items():
            found = re.findall(label + r"([+-]\d+)", text)
            if found:
                values[key] = sum(map(int, found))
        if "下降" in text or "减少" in text or "获得" in text:
            raise ReadError("事件含尚需核对的状态或技能效果")
        hints = list(re.finditer(r"([^\s+：:]+)\s*启发等级\s*\+(\d)", unicodedata.normalize("NFKC", raw)))
        if "启发" in text and (not hints or text.count("启发等级") != len(hints)):
            raise ReadError("无法可靠地将启发等级对应到技能")
        bonus = 0
        for hint in hints:
            for skill in plan.skills:
                if (isinstance(skill, dict) and _skill_text(skill["name"]) == _skill_text(hint[1])
                        and fits_skill(skill, race, plan.style)):
                    bonus += min(24, skill_value(skill, race, plan.style)) * .24 * min(int(hint[2]), 5)
        if not values and not hints:
            raise ReadError("至少一个选项未读到明确的收益")
        gains = {key: values.pop(key) for key in STAT_LABELS if key in values}
        action = Action(str(idx), "outing", f"选项 {idx}", gains, **values)
        ranking = score_actions(state, (action,), plan, scenario)
        if not ranking:
            raise ReadError(f"{race.name}无可比较的事件选项")
        return ranking[0][0] + bonus

    for idx, raw in enumerate(effects, 1):
        parts = re.split(r"分[歧岐支]\s*(\d)", unicodedata.normalize("NFKC", raw))
        if len(parts) == 1:
            choices.append((score(raw, idx), idx))
            continue
        branches = [int(n) for n in parts[1::2]]
        if branches != list(range(1, len(branches) + 1)) or len(branches) < 2:
            raise ReadError("事件分支编号不完整")
        outcomes = [score(parts[0] + " " + effect, idx) for effect in parts[2::2]]
        # There are no observed branch probabilities. Prefer the safer floor.
        choices.append((min(outcomes) * .85 + sum(outcomes) / len(outcomes) * .15, idx))
    if not choices:
        raise ReadError("没有读到事件效果")
    return max(choices, key=lambda row: (row[0], -row[1]))[1]
