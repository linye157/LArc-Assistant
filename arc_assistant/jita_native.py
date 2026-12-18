"""Install a native Jita preset from a verified, player-selected base slot."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import re
import time

from . import jita
from .data import ROOT, normalized, write_json
from .jita_ui import JitaPanel, has_banner, radio, require, targets
from .vision import OCR, ReadError


def native_preset(rows, index, profile, plan, skills, *, threshold=1300):
    if type(threshold) is not int or not 100 <= threshold <= 9999:
        raise ReadError("技能点门槛应为 100–9999")
    result, enabled, _ = jita.recommend(rows, index, profile.race, plan, skills)
    row = result[-1]
    data = row["data"]
    if (data.get("单选框_育成模式") != 5
            or data.get("单选框_比赛跑法") != jita.STYLES.index(profile.style)
            or not all(re.fullmatch(r"[0-9]{5,6}", str(data["uiData"].get(key, "")))
                       for key in ("支援卡", "出战马"))):
        raise ReadError("基础存档须为已核对出战马、借卡与跑法的凯旋门配置")
    changes = {"多选框_使用闹钟": False, "多选框_钻买闹钟": False,
               "多选框_只选满破": True, "多选框_智能加赛": False,
               "输入框_技能点数": str(threshold), "输入框_技能点数2": str(threshold)}
    changes.update({f"单选框_目标值{i}": value // 100 - 1
                    for i, value in enumerate(targets(profile), 1)})
    if not changes.keys() <= data.keys():
        raise ReadError("姬塔配置字段与已标定版本不符")
    data.update(changes)
    digest = sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    row["info"] = "LArc" + digest[:8]
    existing = [r for r in rows if r["info"] == row["info"]]
    if existing and existing != [row]:
        raise ReadError("同名配置内容不同")
    return row, enabled


def install(window, original, row, *, directory=None):
    """Keep all original slots, stage on the same volume and read back the entire file."""
    def idle():
        if window.stop_requested():
            raise ReadError("已停止写入")
        image = window.capture()
        if image.size != (720, 1280):
            raise ReadError("请使用 720×1280 的姬塔设置面板")
        frame = image.resize((360, 640))
        require(frame, "title", "play")
        if has_banner(frame):
            raise ReadError("请先停止姬塔")

    def read():
        return window._call("exec-out", "cat", jita.SAVE)

    idle()
    snapshot = read()
    if jita.parse_presets(snapshot) != original:
        raise ReadError("存档已改变，请重新预览")
    if original[-1] == row:
        return False
    if row in original:
        raise ReadError("同一配置已存在。请在姬塔中读取该存档，或选择新的配置")
    if any(old["info"] == row["info"] for old in original):
        raise ReadError("存档名称已存在")
    folder = directory or ROOT / "verification" / "jita" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "before.local.json").write_bytes(snapshot)
    path = folder / "after.local.json"
    write_json(path, [*original, row])
    payload = path.read_bytes()
    temp = jita.SAVE + "." + sha256(payload).hexdigest()[:16] + ".tmp"
    window._call("push", str(path), temp)
    if window._call("exec-out", "cat", temp) != payload:
        raise ReadError("临时文件回读不一致，未替换原存档")
    idle()
    if read() != snapshot:
        raise ReadError("姬塔已更新存档，未覆盖")
    window._call("shell", "mv", temp, jita.SAVE)
    if read() != payload:
        raise ReadError(f"写入后未核实存档，原文件备份在 {folder}")
    return True


class NativeBatch:
    """Only operate the stopped v26.3 settings panel. Never send game inputs after play."""

    def __init__(self, window, cancelled, *, ocr=None, sleep=time.sleep):
        self.window = window
        self.cancelled = cancelled
        self.ocr = ocr or OCR()
        self.sleep = sleep
        self.submitted = False

    def check(self):
        if self.cancelled() or self.window.stop_requested():
            raise ReadError("已停止助手操作，运行中的姬塔需在模拟器内停止")

    def capture(self, *keys):
        self.check()
        frame = self.window.capture()
        if frame.size != (720, 1280):
            raise ReadError("姬塔连跑需要 720×1280 竖屏")
        small = frame.resize((360, 640))
        if has_banner(small):
            raise ReadError("姬塔已在运行，未继续操作")
        require(small, *keys)
        return frame

    def tap(self, point, wait=.85):
        self.check()
        if self.submitted:
            raise ReadError("已提交姬塔连跑，拒绝再次点击")
        self.window.click(point)
        self.sleep(wait)

    def label(self, frame, label, top, bottom):
        hits = [h for h in self.ocr.scan(frame) if top <= h.point[1] <= bottom
                and h.confidence >= .9 and normalized(h.text) == normalized(label)]
        if len(hits) != 1:
            raise ReadError(f"未唯一识别姬塔「{label}」")
        return hits[0].point

    def load(self, row, profile):
        name = row["info"]
        self.capture("title", "play", "general", "automatic")
        self.tap((505, 1226))
        frame = self.capture("title", "play", "other")
        self.label(frame, name, 139, 182)
        self.tap(self.label(frame, "读取", 139, 182))
        modal = self.capture()
        self.label(modal, "是否读取存档" + name, 595, 660)
        self.tap(self.label(modal, "确认", 668, 725), 1.5)
        frame = self.capture("title", "play", "other", "factors_off", "no_reroll", "normal_close")
        self.label(frame, name, 139, 182)
        self.tap((203, 1224))
        frame = self.capture("title", "play", "training", "stat_rows")
        panel = JitaPanel(self.window, self.ocr, self.check)
        if panel.numbers(frame.resize((360, 640))) != targets(profile):
            raise ReadError("载入后训练目标与备赛单不符")
        self.check()
        self.window._call("shell", "input", "swipe", "410", "1070", "410", "367", "700")
        self.sleep(1.7)
        frame = self.capture("title", "play")
        if not any(f"已设置{len(jita.priorities(row))}个技能" in h.text and h.confidence >= .86
                   for h in self.ocr.scan(frame)):
            raise ReadError("未核实姬塔技能名单数量")
        for y, suffix in [(778, ""), (898, "2")]:
            self.label(frame, row["data"]["输入框_技能点数" + suffix], y-25, y+25)
        self.tap((75, 1229))
        frame = self.capture("title", "play", "general", "automatic")
        self.label(frame, profile.character, 220, 302)
        self.check()
        self.window._call("shell", "input", "swipe", "410", "987", "410", "441", "700")
        self.sleep(1.7)

    def verify_general(self, frame, profile):
        sm = frame.resize((360, 640))
        require(sm, "title", "play", "daily", "off", "normal", "friends_off", "accounts_off")
        require(sm, "double_off", offset=-196)
        # Custom parents / custom deck / alarm must be off. Reuse the audited game presets.
        for y in (155, 200, 245):
            if min(sm.getpixel((16, y))) < 230 or not all(175 < c < 220 for c in sm.getpixel((29, y))):
                raise ReadError("需要关闭自定义种马、自定义卡组和使用闹钟")
        if not radio(sm, 19 + 56*jita.STYLES.index(profile.style), 110):
            raise ReadError("姬塔跑法不符")
        self.label(frame, "凯旋门", 108, 155)
        self.label(frame, "自然回体，有30体力就育成", 557, 606)
        self.label(frame, "育成次数", 611, 643)

    def count_option(self, menu, count):
        # The menu scrolls to the previous selection. Anchor on consecutive
        # ordinary entries, excluding the two "育成1次 (停在...)" variants.
        entries = {}
        for hit in self.ocr.scan(menu):
            x, y = hit.point
            match = re.fullmatch(r"育成([1-9]|10)次", normalized(hit.text))
            if match and hit.confidence >= .9 and 35 <= x <= 125 and 15 <= y < 650:
                number = int(match[1])
                if number in entries:
                    raise ReadError("姬塔次数菜单有重复项")
                entries[number] = hit.point
        if count in entries:
            x, y = entries[count]
            if any(abs(px-x) <= 20 and abs(py-y-50*(n-count)) <= 5
                   for n, (px, py) in entries.items() if abs(n-count) == 1):
                return x, y
        raise ReadError(f"未核实普通育成 {count} 次的菜单项")

    def start(self, row, profile, count):
        if type(count) is not int or not 1 <= count <= 9 or self.submitted:
            raise ReadError("请选择 1–9 次，已启动的任务不会重复提交")
        current = jita.read_presets(self.window)
        if not current or current[-1] != row:
            raise ReadError("请先把与本方案对应的配置追加到存档末尾")
        self.load(row, profile)
        frame = self.capture("title", "play")
        self.verify_general(frame, profile)
        label = f"育成{count}次"
        self.tap((347, 673))
        menu = self.capture("play")
        self.tap(self.count_option(menu, count))
        frame = self.capture("title", "play")
        self.verify_general(frame, profile)
        self.label(frame, label, 650, 697)
        self.check()
        self.submitted = True
        self.window.click((360, 1208))
        for _ in range(12):
            self.sleep(1)
            self.check()
            if has_banner(self.window.capture().resize((360, 640))):
                return
        raise ReadError("已点一次播放，未识别姬塔运行标识，请核对模拟器")

    def observe(self, report, interval=30):
        """Only read the native log and activity banner. Never infer saving from a log."""
        last = None
        misses = 0
        while True:
            self.check()
            if has_banner(self.window.capture().resize((360, 640))):
                misses = 0
            else:
                misses += 1
                if misses >= 3:
                    raise ReadError("姬塔运行标识消失，请核实游戏保存结果。未重新启动")
            try:
                current = jita.read_observation(self.window).describe()
            except (ReadError, ValueError):
                current = "等待姬塔写入训练记录"
            if current != last:
                report(current)
                last = current
            for _ in range(interval * 2):
                self.check()
                self.sleep(.5)
