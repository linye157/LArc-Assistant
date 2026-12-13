from __future__ import annotations

import re
from dataclasses import dataclass

from .data import DATA, DISTANCES, STYLE, normalized, read_json
from .planner import Plan, STYLE_HP_FACTOR, fits_skill, target_stats
from .vision import HOME_PAGES, ReadError, pixel_box


@dataclass(frozen=True)
class Career:
    scenario: str
    character: str
    costume: str
    deck: tuple[dict, ...]
    style: str


def career_plan(career, race, scenario):
    if career.scenario != scenario["id"]:
        raise ReadError("当前剧本没有可用的养成策略")
    skills = tuple(read_json(DATA / "skills.json")) + tuple(
        {"name": f"{label}{kind}○", "kind": "mid_speed", key: option, "reliability": .9}
        for key, options in (("distance", DISTANCES), ("style", STYLE))
        for option, label in options.items() for kind in ("直线", "弯道")
    )
    if any(normalized(card["title"]) == "与你共赏的泡沫" and card["name"] == "曼城茶座"
           for card in career.deck):
        skills += (
            {"name": "浑然忘我", "kind": "early_late_accel", "distance": "long",
             "style": "late", "reliability": .9, "required": True, "energy_cost": .02},
            {"name": "冷却", "kind": "heal", "distance": "long", "recovery": .055},
        )
    # An available skill hint does not guarantee the final character will learn a recovery skill.
    targets = target_stats(race, career.style, scenario=scenario)
    for skill in skills:
        if skill.get("energy_cost") and fits_skill(skill, race, career.style):
            stat_factor = .8 * STYLE_HP_FACTOR[career.style]
            budget = race.meters + targets["stamina"] * stat_factor
            targets["stamina"] = min(scenario["stat_caps"]["stamina"],
                                     targets["stamina"] + round(budget * skill["energy_cost"] / stat_factor))
    return Plan({"name": career.character, "costume": career.costume},
                career.style, career.deck, (), targets, 0, (0, 0, 0), skills, ())


def preview_plan(race, style, profile=None):
    scenario = read_json(DATA / "larc.json")
    if profile and (profile.race != race or profile.style != style):
        raise ReadError("赛事或跑法与方案不符，请重新选择方案")
    career = Career(scenario["id"], profile.character if profile else "未指定",
                    profile.costume if profile else "", (), style)
    plan = career_plan(career, race, scenario)
    return profile.apply(career, plan, {}) if profile else plan


def read_career(runner, style="late"):
    """Inspect the manually chosen lineup by opening read-only panels."""
    vision = runner.vision
    image, page = runner._take(HOME_PAGES)
    if not vision.marker(image, page, "larc") and vision.home(image, page).turn > 2:
        raise ReadError("未识别到凯旋门剧本信息，请确认当前养成剧本")

    runner._click(image, page, "career_menu")
    image, page = runner._take({"inspect_menu"})
    runner._click(image, page, "team")
    image, page = runner._take({"inspect_team"})
    fields = vision.fields(image, page)
    character = vision.text(fields.get("character", ()))
    costume = vision.text(fields.get("costume", ())).strip("[]【】 ")
    if not character or not costume:
        raise ReadError("在编成信息中无法可靠读出角色和服装")

    deck = []
    spec = vision.pages[page]
    for slot, box in enumerate(spec["regions"]["card_slots"], start=1):
        left, top, right, bottom = pixel_box(image, box)
        friend = vision.marker(image, page, f"borrow_{slot}")
        runner._check()
        runner.window.click(((left + right) // 2, (top + bottom) // 2))
        runner._wait(runner.settle)
        card_image, card_page = runner._take({"inspect_card"})
        hits = vision.fields(card_image, card_page)
        name = vision.text(hits.get("name", ()))
        title = vision.text(hits.get("title", ())).strip("[]【】 ")
        level = re.search(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\d)",
                          vision.text(hits.get("level", ())))
        if not name or not title or not level or not 1 <= int(level[1]) <= int(level[2]) <= 50:
            raise ReadError(f"第 {slot} 张协助卡的名称或等级未能完整读取")
        card_type = ("friend" if name == "佐岳鸣" and title in {"黎明将至", "黎明将到"}
                     else _card_type(card_image, vision.pages[card_page]["regions"]["badge"]))
        if name == "佐岳鸣" and title == "黎明将到":
            title = "黎明将至"
        deck.append({"name": name, "title": title, "level": int(level[1]), "type": card_type,
                     "source": "borrow" if friend else "own"})
        runner._click(card_image, card_page, "close")
        image, page = runner._take({"inspect_team"})

    runner._click(image, page, "close")
    image, page = runner._take({"inspect_menu"} | HOME_PAGES)
    if page == "inspect_menu":
        runner._click(image, page, "close")
        runner._take(HOME_PAGES)
    return Career("larc", character, costume, tuple(deck), style)


def _card_type(image, box):
    from collections import Counter

    import numpy as np

    colors = {"speed": (36, 172, 255), "stamina": (255, 109, 89), "power": (255, 139, 34),
              "guts": (255, 97, 153), "wisdom": (2, 191, 125), "friend": (255, 179, 20),
              "group": (114, 192, 36)}
    patch = np.asarray(image.crop(pixel_box(image, box)).convert("RGB"), dtype=int)
    picks = Counter()
    for pixel in patch.reshape(-1, 3):
        if max(pixel) - min(pixel) < 85:
            continue
        distances = {key: sum((x - y) ** 2 for x, y in zip(pixel, color)) for key, color in colors.items()}
        best = min(distances, key=distances.get)
        if distances[best] <= 53 ** 2:
            picks[best] += 1
    ranked = picks.most_common(2)
    if not ranked or ranked[0][1] < 30 or len(ranked) > 1 and ranked[0][1] < 2 * ranked[1][1]:
        return None
    return ranked[0][0]
