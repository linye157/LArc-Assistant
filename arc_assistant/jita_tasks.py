"""Shared race recognition and preview controls. Submissions live in daily.py."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

from .data import DISTANCES, SURFACES, distance_for, normalized
from .jita_ui import has_banner, require
from .vision import OCR, ReadError


SWITCHES = ("日常传奇赛", "限时传奇赛", "限时打大赛")
EVENTS = {
    "限时传奇赛": ("传奇赛事", "传奇赛", "限时传奇赛", "限时传奇赛事"),
    "限时打大赛": ("冠军集会", "冠军大赛", "冠军赛事", "群英联赛"),
}
DONE = re.compile(r"已完成|已结束|已达成|已挑战|已领取|次数用尽|次数不足|已用完|明日再来|未开放|未开启|尚未开始|报名结束|"
                  r"剩余(?:挑战)?(?:次数)?[：:]?0(?:次|/|$)|^0/[1-9]\d*次?$")


def matches_text(hits, labels):
    return [h for h in hits if h.confidence >= .88 and normalized(h.text) in labels]


def unique(hits, label):
    found = matches_text(hits, (label,))
    if len(found) != 1:
        raise ReadError(f"无法唯一核对「{label}」，已停止")
    return found[0].point


def switches(frame, hits):
    small = frame.resize((360, 640))
    require(small, "title", "play")
    result = {}
    for label in SWITCHES:
        x, y = unique(hits, label)
        if not (112 <= x <= 176 and 110 <= y <= 1145):
            raise ReadError("请在姬塔常规页完整显示三项赛事开关")
        left, right = (small.getpixel((x0, round(y / 2))) for x0 in (16, 29))
        if left[0] < 40 and left[2] > 170 and min(right) > 235:
            enabled = True
        elif min(left) > 235 and 170 < min(right) <= max(right) < 220:
            enabled = False
        else:
            raise ReadError(f"未核实「{label}」开关状态")
        result[label] = (enabled, y)
    ys = [y for _, y in result.values()]
    if not all(55 <= b-a <= 68 for a, b in zip(ys, ys[1:])):
        raise ReadError("姬塔任务行间距不符")
    return result


def completed(hits):
    return any(h.confidence >= .7 and DONE.search(h.text.replace(" ", "")) for h in hits)


def event_step(hits, task):
    """Match a title inside the activity menu, never an ordinal or a banner alone."""
    labels = EVENTS[task]
    menu = matches_text(hits, ("赛事活动",))
    targets = matches_text(hits, labels)
    if task == "限时打大赛":
        targets.extend(h for h in hits if h.confidence >= .9 and re.fullmatch(
            r"(?:第[一二三四五六七八九十0-9]+届)?(?:短距离|英里|中距离|长距离|泥地)群英联赛", normalized(h.text)))
    if not menu:
        if completed(hits):
            return "已完成或不可参加，跳过", None
        if any(h.point[1] < 380 for h in targets):
            return "已到目标赛事，未报名或消耗次数", None
        raise ReadError("未核实赛事页或目标详情，停止等待")
    x, y = unique(hits, "赛事活动")
    if (matches_text(hits, ("日常安排",)) and matches_text(hits, ("团队竞技场",))
            and any(h.point[1] < 260 for h in matches_text(hits, ("赛事",)))):
        if 690 < y < 1120:
            return "赛事活动", (x, y)
        raise ReadError("赛事活动入口位置异常")
    unique(hits, "返回")
    tiles = [h for h in targets if y + 65 < h.point[1] < 1090]
    # The league graphic can repeat its own caption. The round and countdown are
    # between the logo and caption on the same card, never on adjacent rows.
    if task == "限时打大赛" and len(tiles) == 2:
        logo, caption = sorted(tiles, key=lambda h: h.point[1])
        x1, y1 = logo.point
        x2, y2 = caption.point
        if (abs(x1-x2) < 24 and 105 <= y2-y1 <= 145 and logo.text == caption.text
                and any(abs(h.point[0]-x2) < 50 and y1 < h.point[1] < y2
                        and h.confidence >= .9 and re.fullmatch(r"第\d+轮进行中", h.text) for h in hits)):
            tiles = [caption]
    if len(tiles) != 1:
        return "未找到唯一目标活动，跳过", None
    tx, ty = tiles[0].point
    # Only associate badges inside this card, never a neighbouring event's status.
    nearby = [h for h in hits if abs(h.point[0]-tx) < 149 and ty-198 <= h.point[1] <= ty+28]
    if completed(nearby):
        return "目标活动已完成或不可参加，跳过", None
    return task, (tx, ty)


@dataclass(frozen=True)
class Candidate:
    point: tuple[int, int]
    rating: int
    distance: str
    surface: str


def best_candidate(candidates):
    options = [c for c in candidates if c.distance in ("S", "A") and c.surface in ("S", "A")]
    if not options:
        raise ReadError("本屏未核实距离和场地均为 A 或 S 的人选，未确认出赛")
    return max(options, key=lambda c: (c.distance == "S", c.surface == "S", c.rating))


def roster(hits):
    titles = ("选择出赛优俊少女", "选择参赛优俊少女", "选择出战优俊少女",
              "出赛优俊少女选择", "选择出场优俊少女")
    if (not any(h.point[1] < 245 for h in matches_text(hits, titles))
            or not any(h.point[1] > 980 for h in matches_text(hits, ("确定", "确认")))
            or any("继承" in h.text or "育成" in h.text for h in hits)):
        raise ReadError("请停在日常传奇赛选人页，显示评价分和适应性表")
    _, bottom = unique(hits, "跑法适应性")
    # Use only complete score tiles below the aptitude table and above the toolbar.
    scores = {}
    for h in hits:
        x, y = h.point
        if (h.confidence >= .93 and bottom + 130 < y < 964
                and re.fullmatch(r"[1-9]\d?,\d{3}", h.text)
                and any(abs(x-column) < 20 for column in (90, 224, 358, 492, 626))):
            scores[x, y-70] = int(h.text.replace(",", ""))
    if not scores or len(scores) > 10:
        raise ReadError("未核实可预览的头像与评价分，请关闭因子显示")
    return scores


def grade(hits, row, label):
    _, y = unique(hits, row)
    x, ly = unique([h for h in hits if abs(h.point[1]-y) < 12], label)
    letters = [h.text for h in hits if h.confidence >= .91 and re.fullmatch("[SABCDEFG]", h.text)
               and 32 <= h.point[0]-x <= 72 and abs(h.point[1]-ly) <= 10]
    return letters[0] if len(letters) == 1 else "?"


def race_conditions(hits, top, bottom):
    """Read the race header, never infer the race from a selected runner's grades."""
    found = set()
    for h in hits:
        if top <= h.point[1] <= bottom and h.confidence >= .88:
            for surface, meters in re.findall(r"(草地|泥地)(\d{3,4})米", normalized(h.text)):
                if 800 <= int(meters) <= 4500:
                    found.add((distance_for(int(meters)), "turf" if surface == "草地" else "dirt", int(meters)))
    if len(found) != 1:
        raise ReadError("未读清唯一的场地和距离")
    return found.pop()


def selected(frame, point):
    # Four green brackets wrap the selected portrait. The medal and face are inside.
    import numpy as np
    x, y = point
    rgb = np.asarray(frame.crop((x-67, y-68, x+67, y+64)), dtype=float)
    r, g, b = rgb.transpose(2, 0, 1)
    mask = (g > 145) & (g > r*1.16) & (g > b*1.4)
    return sum(area.sum() > 60 for area in
               (mask[:40, :40], mask[:40, -40:], mask[-40:, :40], mask[-40:, -40:])) >= 3


def compact_grade(frame, ocr, y):
    # This table displays only the two relevant grades. Full-screen OCR drops single letters.
    values = []
    for a in (11, 13, 15):
        box = ((558-a)/720, (y-a)/1280, (558+a)/720, (y+a)/1280)
        for h in ocr.line(frame, box):
            if h.confidence >= .82 and re.fullmatch("[SABCDEFG]", h.text.upper()):
                values.append(h.text.upper())
    return values[0] if len(values) >= 2 and len(set(values)) == 1 else "?"


class RaceTasks:
    def __init__(self, window, cancelled, ocr=None):
        self.window = window
        self.cancelled = cancelled
        self.ocr = ocr or OCR()

    def check(self):
        if self.cancelled() or self.window.stop_requested():
            raise ReadError("已停止赛事操作")

    def read(self):
        self.check()
        frame = self.window.capture()
        small = frame.resize((360, 640))
        # Race banners can also contain red and white. Jita's white strip starts at y=0.
        if frame.size != (720, 1280) or (has_banner(small) and
                sum(min(small.getpixel((x, 1))) > 215 for x in range(78, 170)) > 55):
            raise ReadError("需要 720×1280 竖屏并停止姬塔运行")
        return frame, self.ocr.scan(frame)

    def tap(self, point):
        self.check()
        self.window.click(point)
        time.sleep(.65)

    def disable(self):
        state = switches(*self.read())
        for label in SWITCHES:
            enabled, y = state[label]
            if enabled:
                self.tap((46, y))
                state = switches(*self.read())
                if state[label][0]:
                    raise ReadError(f"未确认「{label}」关闭，未重试")
        if any(on for on, _ in state.values()):
            raise ReadError("未核实全部开关关闭")
        return "已核实三项赛事开关关闭，未启动姬塔"

    def enter(self, task):
        submitted = set()
        previous = None
        for _ in range(10):
            _, hits = self.read()
            try:
                step = event_step(hits, task)
            except ReadError:
                previous = None
                time.sleep(.35)
                continue
            label, point = step
            if previous == step:
                if point is None:
                    return label
                if label not in submitted:
                    submitted.add(label)
                    self.tap(point)
                    previous = None
                    continue
            previous = step
            time.sleep(.35)
        raise ReadError("赛事入口未切换或页面不稳定，已停止，未重复点击")

    def preview(self, distance, surface, *, race=None):
        _, hits = self.read()
        scores = roster(hits)
        compact = unique(hits, "跑法适应性")[1] < 370
        if compact:
            actual = race_conditions(hits, 85, 145)
            if actual[:2] != (distance, surface) or (race and actual != race):
                raise ReadError("选人页与目标赛道不符")
            race = actual
        elif race:
            raise ReadError("自动参赛仅支持包含赛道和适应性简表的选人页")

        def current_candidate(point):
            for _ in range(5):
                frame, hits = self.read()
                if not compact or selected(frame, point):
                    break
                time.sleep(.25)
            else:
                raise ReadError("未核实头像选中框，未重复点击")
            current = roster(hits)
            if len(current) != len(scores) or any(
                not any(abs(x-u) < 7 and abs(y-v) < 7 and rating == score
                        for (u, v), score in current.items())
                for (x, y), rating in scores.items()
            ):
                raise ReadError("预览时名单已变化，未确认出赛")
            if compact:
                if (race_conditions(hits, 85, 145) != race
                        or not matches_text(hits, ("适应性",))
                        or not any(abs(h.point[1]-214) < 10 for h in matches_text(hits, (SURFACES[surface],)))
                        or any(selected(frame, p) for p in scores if p != point)):
                    raise ReadError("选人页赛道或选中框变化")
                label = self.ocr.line(frame, (459/720, 242/1280, 546/720, 277/1280))
                if not (matches_text(label, (DISTANCES[distance],)) or
                        any(abs(h.point[1]-260) < 10 for h in matches_text(hits, (DISTANCES[distance],)))):
                    return Candidate(point, scores[point], "?", "?")
                return Candidate(point, scores[point], compact_grade(frame, self.ocr, 260),
                                 compact_grade(frame, self.ocr, 214))
            return Candidate(point, scores[point], grade(hits, "距离适应性", DISTANCES[distance]),
                             grade(hits, "场地适应性", SURFACES[surface]))

        candidates = []
        for point in scores:
            self.tap(point)
            candidates.append(current_candidate(point))
        winner = best_candidate(candidates)
        if candidates[-1] != winner:
            self.tap(winner.point)
        if current_candidate(winner.point) != winner:
            raise ReadError("复核人选时适应性变化，未确认出赛")
        return winner

    def select(self, distance, surface):
        winner = self.preview(distance, surface)
        return (f"本屏推荐 {winner.rating:,} · {DISTANCES[distance]} {winner.distance} · {SURFACES[surface]} {winner.surface}。"
                "请核对当前头像及适应性，未点击确定")
