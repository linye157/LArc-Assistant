"""Read the evolution dialog without identifying cards or actors by artwork."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from .data import normalized
from .vision import ReadError

EVOLUTION_SELECT = "flow_skill_evolutions"
EVOLUTION_CONFIRM = "flow_skill_evolutions_confirm"


@dataclass(frozen=True)
class EvolutionRow:
    base: str
    name: str
    radio: tuple[int, int] | None
    selected: bool


def _read_name(vision, image, box):
    hits = [hit for hit in vision.ocr.scan(image, box) if hit.confidence >= .85]
    if len(hits) != 1 or not normalized(hits[0].text):
        raise ReadError("进化栏原技能或目标技能名称不明确")
    return hits[0].text


def _pixel(image, x, y):
    return image.getpixel((round(x * image.width), round(y * image.height)))[:3]


def _button_color(image, x, y):
    samples = [_pixel(image, x + dx, y + dy) for dx in (-.004, 0, .004) for dy in (-.003, 0, .003)]
    return tuple(median(channel) for channel in zip(*samples))


def _green(rgb):
    r, g, b = rgb
    return g > 165 and g - r > 45 and b < 95


def read_evolution_rows(image, vision, page):
    """Use green section headers and column offsets (not the names or icon art) to locate rows."""
    if page not in {EVOLUTION_SELECT, EVOLUTION_CONFIRM}:
        raise ReadError("不是技能进化页")
    image = image.convert("RGB")
    h = image.height
    close_y = .812
    spans = []
    for y in range(round(.088 * h), round(close_y * h)):
        if all(_green(image.getpixel((round(x * image.width), y))) for x in (.63, .71, .78)):
            if spans and y == spans[-1][1] + 1:
                spans[-1][1] = y
            else:
                spans.append([y, y])
    starts = [y0 / h for y0, y1 in spans if .011 <= (y1 - y0 + 1) / h <= .025]
    if not starts or abs(starts[0] - .094) > .012 or len(starts) > 4:
        raise ReadError("未完整识别技能进化分组")

    if page == EVOLUTION_CONFIRM:
        # Confirmation must show the full list; a thumb means there may be unseen selections.
        pixels = [_pixel(image, .965, y / h) for y in range(round(.095 * h), round(close_y * h))]
        if sum(75 <= r < 175 and 0 < b - r < 45 and b - g > 8 for r, g, b in pixels) > .025 * h:
            raise ReadError("进化确认列表未完整显示")

    result = []
    for y in starts:
        base = _read_name(vision, image, (.208, y + .035, .68, y + .062))
        left = .311 if page == EVOLUTION_SELECT else .208
        name_bottom = y + .241
        if name_bottom > close_y:
            raise ReadError("有进化选项被裁切")
        name = _read_name(vision, image, (left, y + .209, .84, name_bottom))
        if page == EVOLUTION_CONFIRM:
            result.append(EvolutionRow(base, name, None, True))
            continue
        radio_x, radio_y = .0894, y + .272
        if radio_y >= close_y:
            raise ReadError("有进化按钮被裁切")
        rgb = _button_color(image, radio_x, radio_y)
        selected = _green(rgb)
        if not selected and not (175 <= min(rgb) and max(rgb) - min(rgb) <= 24):
            raise ReadError("无法确认技能进化按钮的状态")
        result.append(EvolutionRow(base, name, (round(radio_x * image.width), round(radio_y * h)), selected))
    return result


def evolution_pairs(rows):
    pairs = [(normalized(row.base), normalized(row.name)) for row in rows]
    if not pairs or len({base for base, _ in pairs}) != len(pairs):
        raise ReadError("进化候选重复或无法辨认")
    return pairs


def enabled_evolution_submit(image, vision):
    if not _green(_button_color(image.convert("RGB"), .60, .922)):
        raise ReadError("进化选择未全部完成，确定按钮不可用")
    return vision.named_target(image, (.51, .875, .94, .965), ("确定",))
