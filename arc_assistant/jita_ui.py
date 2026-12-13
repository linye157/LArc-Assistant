"""Guarded Jita v26.3 handoff. All coordinates are in a 360 x 640 reference view."""
from __future__ import annotations

import time
from functools import lru_cache

from PIL import ImageChops, ImageStat

from .data import DATA, STATS, read_json
from .jita import STYLES
from .vision import ReadError, image_from_template


@lru_cache(maxsize=1)
def controls():
    return {key: (x, y, image_from_template({"png": png}))
            for key, (x, y, png) in read_json(DATA / "jita-ui.json").items()}


def matches(frame, key, offset=0, tolerance=6):
    x, y, ref = controls()[key]
    y += offset
    actual = frame.crop((x, y, x + ref.width, y + ref.height))
    return sum(ImageStat.Stat(ImageChops.difference(ref, actual)).mean) / 3 <= tolerance


def require(frame, *keys, offset=0):
    for key in keys:
        if not matches(frame, key, offset):
            raise ReadError(f"姬塔控件未核实：{key}，请检查设置或版本")


def offset_for(frame, key):
    import numpy as np
    x, y, ref = controls()[key]
    strip = np.asarray(frame.crop((x, 32, x + ref.width, 587)), dtype="int16")
    template = np.asarray(ref, dtype="int16")
    errors = [abs(strip[i:i+ref.height] - template).mean()
              for i in range(len(strip) - ref.height + 1)]
    best = min(range(len(errors)), key=errors.__getitem__)
    if errors[best] > 9 or any(v <= errors[best] + 2 and abs(i-best) > 2 for i, v in enumerate(errors)):
        raise ReadError(f"姬塔未找到唯一可核实的控件：{key}")
    return best + 32 - y


def radio(frame, x, y):
    r, g, b = frame.getpixel((x - 5, y))
    return b > 140 and b - r > 90 and b - g > 45


def targets(profile):
    # Jita displays integer hundreds. Keep the preparation plan unchanged.
    values = [(profile.targets[k] + 99) // 100 * 100 for k in STATS]
    if not all(100 <= n <= 1600 for n in values):
        raise ReadError("姬塔只标定了 100–1600 的目标值")
    return values


class JitaPanel:
    def __init__(self, window, ocr, check):
        self.window = window
        self.ocr = ocr
        self.check = check

    def frame(self, *, panel=True):
        self.check()
        image = self.window.capture()
        if image.size != (720, 1280):
            raise ReadError("姬塔 v26.3 目前仅标定 720×1280 竖屏")
        image = image.resize((360, 640))
        if panel:
            require(image, "title", "play")
        return image

    def tap(self, x, y, delay=.48, *, panel=True):
        self.check()
        self.window.click((2*x, 2*y))
        time.sleep(delay)
        return self.frame(panel=panel)

    def scroll(self, start, end):
        self.check()
        self.window._call("shell", "input", "swipe", "410", str(start), "410", str(end), "700")
        time.sleep(1.5)
        return self.frame()

    def open(self):
        frame = self.frame(panel=False)
        if has_banner(frame) or not matches(frame, "float", tolerance=26):
            raise ReadError("需要未运行的姬塔，悬浮球收在右上角")
        opened = self.tap(352, 16, .24, panel=False)
        if matches(opened, "float", tolerance=26):
            raise ReadError("未核实悬浮球展开，未启动")
        menu = self.tap(342, 16, .55, panel=False)
        if not matches(menu, "green", tolerance=24):
            raise ReadError("未确认姬塔绿色播放键")
        self.window.click((490, 173))
        for _ in range(14):
            time.sleep(1)
            candidate = self.frame(panel=False)
            if matches(candidate, "title") and matches(candidate, "play"):
                return candidate
        raise ReadError("未看到姬塔设置页，不重复启动")

    def numbers(self, frame):
        scaled = frame.resize((1080, 1920))
        values = []
        for y in range(80, 201, 30):
            hits = self.ocr.line(scaled, (109/360, (y-8)/640, 145/360, (y+8)/640))
            if len(hits) != 1 or not hits[0].text.isdecimal() or hits[0].confidence < .90:
                raise ReadError("无法核对姬塔训练目标")
            values.append(int(hits[0].text))
        return values

    def training(self, frame, profile):
        if not matches(frame, "training"):
            frame = self.scroll(223, 1120)
        require(frame, "training", "stat_rows", "custom_off")
        desired = targets(profile)
        actual = self.numbers(frame)
        for i, value in enumerate(desired):
            if actual[i] == value:
                continue
            menu = self.tap(175, 80 + i * 30)
            shift = offset_for(menu, "dropdown")
            frame = self.tap(125, 137 + shift + (value // 100 - 1) * 25)
            require(frame, "training", "stat_rows")
        if self.numbers(frame) != desired:
            raise ReadError("姬塔目标值与方案不符")
        # Keep Jita's weights, except for the low stamina preset before the Derby.
        if any(m["stat"] == "stamina" for m in profile.training_milestones):
            if not (matches(frame, "middle") or matches(frame, "high", offset=30)):
                menu = self.tap(265, 110)
                require(menu, "priorities")
                frame = self.tap(226, 162)
                require(frame, "training", "middle")
        frame = self.scroll(1070, 367)
        offset = offset_for(frame, "skill_points")
        if not 50 < 368 + offset < 445:
            raise ReadError("技能点设置未完整显示")
        require(frame, "dates", offset=offset)
        for y in (391, 451):
            delta = offset + y - 391
            if not matches(frame, "points", delta, tolerance=9):
                focused = self.tap(123, y + offset)
                require(focused, "skill_points", offset=offset)
                self.check()
                self.window._call("shell", "input", "keyevent", "123", *(["67"] * 6))
                self.window._call("shell", "input", "text", "9999")
                time.sleep(.35)
                frame = self.frame()
                if not matches(frame, "points", delta, tolerance=9):
                    raise ReadError("姬塔技能点门槛未确认")
        if not all(matches(frame, "points", offset + i, tolerance=9) for i in (0, 60)):
            raise ReadError("姬塔两档技能点门槛未同时确认")
        require(frame, "dates", offset=offset)
        race = self.scroll(1000, 365)
        dy = offset_for(race, "extra")
        require(race, "schedule", offset=dy)
        if not matches(race, "no_races", dy):
            race = self.tap(24, 376 + dy)
        require(race, "extra", "no_races", "schedule", offset=dy)

    def configure(self, frame, profile, clocks):
        # Single entry from the top of the General tab only.
        require(frame, "title", "play", "general", "automatic", "count", "no_diamonds", "double_off")
        if not matches(frame, "stop_selected"):
            menu = self.tap(173, 532)
            require(menu, "stop_option")
            frame = self.tap(82, 233)
        require(frame, "stop_selected", "general")
        x = 19 + 56 * STYLES.index(profile.style)
        if not radio(frame, x, 246):
            frame = self.tap(x, 246)
        if not radio(frame, x, 246):
            raise ReadError("姬塔比赛跑法不符")
        if clocks not in (0, 5):
            raise ReadError("已标定的闹钟上限为 0 或 5")
        if matches(frame, "clock_enabled") != bool(clocks):
            frame = self.tap(24, 381)
        self.verify_limits(frame, 0, clocks)
        self.training(self.tap(102, 612), profile)
        other = self.tap(252, 612)
        require(other, "other", "factors_off", "fast_off", "no_reroll", "normal_close")
        general = self.tap(37, 612)
        self.verify_limits(general, 0, clocks)
        if not radio(general, x, 246):
            raise ReadError("返回常规页后跑法发生变化")
        lower = self.scroll(987, 441)
        dy = offset_for(lower, "daily")
        if matches(lower, "daily_on", dy + 114):
            lower = self.tap(23, 465 + dy)
            time.sleep(.6)
            lower = self.frame()
        self.verify_final(lower, clocks)
        return lower

    @staticmethod
    def verify_limits(frame, offset, clocks):
        require(frame, "stop_selected", "no_diamonds", "double_off", offset=offset)
        require(frame, "toggle_off", offset=offset)
        require(frame, "toggle_off", offset=offset + 165)
        if clocks == 5:
            require(frame, "clock_enabled", "clocks", offset=offset)
        else:
            require(frame, "toggle_off", offset=offset - 30)

    @classmethod
    def verify_final(cls, frame, clocks):
        require(frame, "title", "play")
        dy = offset_for(frame, "daily")
        require(frame, "off", "normal", "friends_off", "accounts_off", offset=dy)
        cls.verify_limits(frame, dy - 196, clocks)

    def start(self, clocks, submitted):
        final = self.frame()
        self.verify_final(final, clocks)
        self.check()
        submitted()
        self.window.click((360, 1208))


def has_banner(frame):
    """The running overlay has a white strip with red text at the top."""
    pixels = list(frame.crop((55, 0, 172, 15)).getdata())
    return (sum(r > 170 and r-g > 65 and r-b > 65 for r, g, b in pixels) > 18
            and sum(min(p) > 224 for p in pixels) > 400)
