"""Local, bounded Android race queue. Each transition sends at most one input."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
import time

from .data import ROOT, normalized, write_json
from .legend import PREFERRED, UNLOCK, hishi_detail, open_card
from .jita_tasks import (EVENTS, RaceTasks, compact_grade, event_step, race_conditions,
                         roster, selected)
from .vision import ReadError

SWEEP = "日常赛事"
LEGEND = "日常传奇赛"
ARENA = "团队竞技场"
CLAIM = "领取日常奖励"
TASKS = (SWEEP, LEGEND, ARENA, *EVENTS, CLAIM)


@dataclass
class Screen:
    frame: object
    hits: list

    def find(self, label, top=0, bottom=1280, left=0, right=720, confidence=.88):
        return [h for h in self.hits if h.confidence >= confidence
                and top <= h.point[1] <= bottom and left <= h.point[0] <= right
                and normalized(h.text) == normalized(label)]

    def has(self, *labels):
        return all(self.find(label) for label in labels)

    def button(self, *args):
        hits = self.find(*args)
        if len(hits) != 1:
            raise ReadError(f"未找到唯一的「{args[0]}」")
        return hits[0].point

    def matches(self, pattern, top=0, bottom=1280, left=0, right=720, confidence=.88):
        return [h for h in self.hits if h.confidence >= confidence
                and top <= h.point[1] <= bottom and left <= h.point[0] <= right
                and re.fullmatch(pattern, h.text.replace(" ", ""))]

    def tickets(self):
        counts = self.matches(r"[0-9]/[1-9]", 0, 60, 595)
        if len(counts) != 1:
            raise ReadError("未读清右上角剩余赛事券")
        return int(counts[0].text[0])

    def menu(self):
        return self.find("赛事", 125, 235) and self.has("团队竞技场", "赛事活动", "日常安排")

    def lobby(self):
        return self.has("TP", "RP", "主页", "招募") and self.find("养成", 990, 1150)

    def schedule(self):
        return self.find("日常安排", 700, 850) and self.find("日常赛事", 920, 1050)

    def schedule_back(self):
        if self.schedule() and all(self.frame.getpixel((x, 1110))[1] > 175
                                   and self.frame.getpixel((x, 1110))[2] < 65 for x in (80, 95, 175)):
            return (132, 1110)
        return self.button("返回", 1050, 1160)

    def safe_cost(self):
        return not any(re.search(r"宝石|钻石|有偿|购买|回复|补充|兑换|消耗金币", h.text)
                       for h in self.hits)

    def empty_items(self):
        from PIL import ImageStat
        return all(min(ImageStat.Stat(self.frame.crop((x-25, 730, x+25, 780))).mean) > 240
                   for x in (304, 416))


class DailyQueue(RaceTasks):
    def __init__(self, window, cancelled, report, *, ocr=None, output=None):
        super().__init__(window, cancelled, ocr)
        self.report = report
        self.output = output or ROOT / "verification" / "daily" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.history = []
        self.last = None
        self.task = ""

    def note(self, message, state="运行中"):
        self.history.append({"task": self.task, "message": message})
        write_json(self.output / "progress.json", {"state": state, "steps": self.history})
        self.report(f"{self.task} · {message}" if self.task else message)

    def read(self):
        frame, hits = super().read()
        self.last = Screen(frame, hits)
        return frame, hits

    def wait(self, label, identify, attempts=14):
        """A recognizer returns a stable value, or None while loading. Never retry input."""
        previous = None
        reason = ""
        for _ in range(attempts):
            self.read()
            try:
                value = identify(self.last)
            except ReadError as exc:
                reason = str(exc)
                value = None
            if value is not None and value == previous:
                self.check()
                return value
            previous = value
            time.sleep(.32)
        raise ReadError(f"等待{label}超时，未重复点击。" + reason)

    def press(self, label, identify, attempts=14):
        point = self.wait(label, identify, attempts)
        self.note(label)
        self.tap(point)

    def menu(self, *, allow_schedule=False):
        def location(s):
            if s.menu():
                return "赛事"
            if s.schedule():
                return "日常安排"
            if s.lobby():
                return "主页"
            if s.has(ARENA, "团队编成", "参赛记录", "返回"):
                return ARENA
            if s.find("赛事活动", 600, 850) and s.find("返回", 1050, 1160):
                return "赛事活动"
        page = self.wait("游戏主页或赛事页", location)
        if page == "赛事" or (allow_schedule and page == "日常安排"):
            return page
        if page == "主页":
            self.tap((526, 1248))
        elif page == "日常安排":
            self.tap(self.last.schedule_back())
        else:
            self.tap(self.last.button("返回", 1050, 1160))
        self.wait("赛事页", lambda s: "赛事" if s.menu() else None)

    def daily(self, legend, cup, target):
        if self.menu(allow_schedule=True) != "日常安排":
            self.press("打开日常安排", lambda s: s.button("日常安排") if s.menu() else None)
        def tile(s):
            if not s.schedule():
                return None
            if legend:
                return s.button("传奇赛事", 920, 1050, 360, 700, .80)
            return s.button("日常赛事", 920, 1050, 80, 345)
        point = self.wait(self.task, tile)
        x = 600 if legend else 306
        if self.last.matches(r"0/[1-9]", 815, 872, x-40, x+40, .70):
            return "次数已用完，跳过"
        self.tap(point)
        title = "日常传奇赛事" if legend else SWEEP
        count = self.wait("赛事券", lambda s: s.tickets() if s.find(title, 0, 80) else None)
        if count == 0:
            self.tap(self.last.button("返回", 1020, 1150))
            return "次数已用完，跳过"
        if legend:
            if count != 1:
                raise ReadError("日常传奇券数量异常")
            card = None
            if target in (PREFERRED, UNLOCK):
                card = open_card(self, target == PREFERRED)
                target = card.course
            else:
                self.press(f"选择{target}", lambda s: s.button(target, 475, 1010)
                           if s.find(title, 0, 80) and s.tickets() == count else None)

            def opponent(s):
                if not s.find(title, 0, 80) or s.tickets() != 1:
                    return None
                race = race_conditions(s.hits, 620, 1000)
                if card and card.hishi and (race != ("short", "turf", 1200) or not hishi_detail(s.frame)):
                    raise ReadError("未核实菱曙及草地 1200 米")
                return s.button(target, 620, 1000, 25, 250), race

            point, expected = self.wait("核对传奇对手及赛道", opponent)
            self.tap(point)
        else:
            self.press(f"选择{cup}", lambda s: s.button(cup, 590, 960)
                       if s.find(title, 0, 80) and s.has("月光奖", "木星杯") else None)
            def difficulty(s):
                rows = s.find(cup, 610, 1000, 40, 245)
                if len(rows) == 3 and s.find(title, 0, 80) and s.tickets() == count:
                    return max(rows, key=lambda h: h.point[1]).point
            self.press("查看第三档赛事", difficulty)

        def details(s):
            if not s.has("赛事详情", "取消") or not s.safe_cost():
                return None
            if legend:
                if not s.has("传奇赛事", target):
                    return None
            elif not (s.has(cup, "多次参赛开") and s.matches(r"参赛人数.*")):
                return None
            return race_conditions(s.hits, 320, 540), s.button("参赛", 1100, 1250)
        race, point = self.wait("赛事详情", details)
        if legend and race != expected:
            raise ReadError("传奇赛道变化，未参赛")
        self.tap(point)
        self.choose_runner(race)
        if legend:
            self.legend_finish(target)
        else:
            self.sweep_finish(count)
        return f"已完成，使用 {count} 张券"

    def choose_runner(self, race):
        self.wait("选人页", lambda s: race_conditions(s.hits, 85, 145) if roster(s.hits) else None)
        winner = self.preview(*race[:2], race=race)
        self.note(f"{race[2]} 米 · 评价 {winner.rating:,} · 距离 {winner.distance} · 场地 {winner.surface}")
        def confirm(s):
            if (race_conditions(s.hits, 85, 145) != race or not s.safe_cost()
                    or not any(abs(x-winner.point[0]) < 7 and abs(y-winner.point[1]) < 7
                               and score == winner.rating for (x, y), score in roster(s.hits).items())
                    or not selected(s.frame, winner.point)
                    or compact_grade(s.frame, self.ocr, 260) != winner.distance):
                return None
            return s.button("确定", 1010, 1130)
        self.press("复核并确认人选", confirm)

    def sweep_finish(self, count):
        def quote(s):
            if (s.has("一键参赛", "取消", "持有") and s.safe_cost()
                    and s.matches(fr"{count}/{count}", 600, 690)
                    and s.matches(fr"{count}/([1-9])0/\1", 690, 750)
                    and s.find(f"消耗{count}", 825, 890)):
                return s.button("参赛", 770, 850)
        self.press(f"使用 {count} 张日常券", quote)
        def result(s):
            if s.has("参赛结果", "关闭"):
                return "总计"
            if s.matches(r"第\d+次", 480, 610) and s.find("结束", 1120, 1240):
                return "动画"
        if self.wait("日常结果", result, 28) == "动画":
            self.tap(self.last.button("结束", 1120, 1240))
        self.press("关闭参赛结果", lambda s: s.button("关闭", 1100, 1240) if s.has("参赛结果") else None)
        def after(s):
            if s.has("限时特卖开售", "前往限时特卖", "取消"):
                return "特卖"
            if s.has("月光奖", "木星杯") and s.tickets() == 0:
                return "用完"
            if s.find(SWEEP, 0, 80) and s.has("困难", "普通") and s.tickets() == 0:
                return "难度列表"
        if self.wait("剩余次数", after) == "特卖":
            self.tap(self.last.button("取消"))
            self.wait("日常券清零", lambda s: None if (stage := after(s)) == "特卖" else stage)
        if after(self.last) == "难度列表":
            self.tap(self.last.button("返回", 1020, 1150, 30, 135, .82))
            self.wait("返回杯赛列表", lambda s: "用完" if after(s) == "用完" else None)
        self.tap(self.last.button("返回", 1020, 1150, 30, 135, .82))
        self.wait("日常安排", lambda s: "已返回" if s.schedule() or s.menu() else None)

    def item_quote(self, arena, *, limited=None):
        def quote(s):
            if not (s.has("选择道具", "请选择道具", "取消") and s.safe_cost() and s.empty_items()):
                return None
            if arena:
                before = s.matches(r".*[1-5]/5", 805, 875, 200, 440)
                after = s.matches(r"[0-4]/5", 805, 875, 485, 630)
                if (not s.has("竞技值") or len(before) != 1 or len(after) != 1
                        or int(before[0].text[-3]) != int(after[0].text[0]) + 1
                        or not s.matches("竞技值消[耗托]1", 910, 955)):
                    return None
            elif limited is not None:
                if not (s.has("持有", "消耗1") and s.matches(f"{limited}/3{limited-1}/3", 800, 870)):
                    return None
            elif not (s.has("持有", "消耗1") and s.matches("1/10/1", 800, 870)):
                return None
            return s.button("参赛", 865, 925, 410, 620)
        self.press("扣 1 竞技值" if arena else "使用 1 张传奇券", quote)

    def legend_finish(self, target, *, limited=None):
        self.press("核对参赛名单", lambda s: s.button("继续", 1120, 1230)
                   if s.matches(re.escape(target) + ".*", 20, 130)
                   and len(s.matches("人气第.*")) >= 2 and s.has("返回") else None, 24)
        self.item_quote(False, limited=limited)

        def view(s):
            if not s.has("前往赛事", "更改战术"):
                return None
            point = s.button("查看结果", 1120, 1230)
            # A first challenge can have a locked, grey result shortcut.
            x, y = point
            if 170 <= x <= 320 and all(max(s.frame.getpixel((x+dx, y))) < 210 for dx in (-70, 70)):
                return "首次", s.button("前往赛事", 1120, 1230)
            return "结果", point

        mode, point = self.wait("传奇赛观看方式", view, 24)
        self.tap(point)
        if mode == "首次":
            self.press("观看首次传奇赛", lambda s: s.button("参赛", 1120, 1230)
                       if s.matches(re.escape(target)+".*", 20, 130) and s.safe_cost() else None, 30)

        def result(s, *, animation=True):
            if s.has("获得奖杯", "初次奖励", "关闭"):
                return "奖杯"
            if s.has("排名表", "继续"):
                return "排名"
            if animation and s.find("第", 740, 900) and s.find("名", 740, 900) and len(s.hits) < 10:
                return "动画"
        stage = self.wait("传奇赛名次", result, 120 if mode == "首次" else 30)
        if stage == "动画":
            self.tap((360, 1052))
            stage = self.wait("传奇赛排名或奖杯", lambda s: result(s, animation=False), 30)
        if stage == "奖杯":
            self.tap(self.last.button("关闭"))
        self.press("关闭排名", lambda s: s.button("继续", 1120, 1230) if s.has("排名表") else None)
        self.press("领取传奇奖励", lambda s: s.button("继续", 1120, 1230) if s.has("获得奖励") else None)
        if limited is not None:
            def after(s):
                if s.has("限时特卖开售", "取消", "前往限时特卖"):
                    return "特卖"
                if s.find("传奇赛事", 0, 80) and s.tickets() == limited-1:
                    return "已扣券"
            if self.wait("限时传奇赛剩余券", after, 24) == "特卖":
                self.tap(self.last.button("取消"))
                def dismissed(s):
                    if after(s) == "已扣券":
                        return "已扣券"
                    if s.has("获得奖励", "继续") and not s.has("前往限时特卖"):
                        return "奖励"
                if self.wait("关闭特卖", dismissed) == "奖励":
                    self.tap(self.last.button("继续", 1120, 1230))
                    self.wait("限时券扣除", lambda s: "已扣券" if after(s) == "已扣券" else None, 24)
            return
        self.wait("传奇次数清零", lambda s: "已完成" if
                  (s.schedule() and s.matches("0/1", 815, 875, 545, 660))
                  or (s.find("日常传奇赛事", 0, 80) and s.tickets() == 0) else None, 24)
        if not self.last.schedule():
            self.tap(self.last.button("返回", 1020, 1150))

    def limited_legend(self, target):
        """Run only from a verified limited event, spending existing tickets in order."""
        def remaining(s):
            if s.find("传奇赛事", 0, 80) and s.matches("[0-3]/3", 0, 65, 590):
                return s.tickets()
        count = self.wait("限时传奇赛次数", remaining)
        for n in range(count, 0, -1):
            self.note(f"{target} · 剩余 {n} 张传奇券")
            def card(s):
                if remaining(s) == n:
                    return race_conditions(s.hits, 610, 990), s.button(target, 620, 1000, 25, 250)
            race, point = self.wait("传奇赛项目", card)
            self.tap(point)
            self.press("进入限时传奇赛选人", lambda s: s.button("参赛", 1100, 1250)
                       if s.has("赛事详情", target, "取消") and s.safe_cost()
                       and race_conditions(s.hits, 320, 540) == race else None)
            self.choose_runner(race)
            self.legend_finish(target, limited=n)
        self.note("已核实限时传奇券用完")

    def arena(self):
        self.menu()
        self.press("打开竞技场", lambda s: s.button(ARENA) if s.menu() else None)
        def battle(s):
            if s.has(ARENA, "团队编成", "参赛记录"):
                if s.matches(r".*0/5", 15, 75, 460, 625):
                    return "不足"
                return s.button("团队赛事")
        point = self.wait("团队赛事", battle, 22)
        if point == "不足":
            self.tap(self.last.button("返回"))
            return "竞技值不足，跳过"
        self.tap(point)
        def opponent(s):
            power = s.matches(r"[1-9]\d{4,5}", 355, 970, 60, 205)
            if s.has(ARENA, "选择对战对手") and len(power) == 3:
                return min(power, key=lambda h: int(h.text)).point
        self.press("选择评分最低的对手", opponent)
        self.press("确认对阵", lambda s: s.button("继续", 1020, 1130)
                   if s.has(ARENA, "对阵", "返回") else None, 24)
        self.item_quote(True)
        self.press("查看各赛事结果", lambda s: s.button("查看各赛事结果", 1140, 1260)
                   if s.has("对阵", "参赛前") else None, 24)
        def standings(s):
            if s.has("赛事结束", "继续") and len(s.find("对阵")) >= 3:
                return "总计"
            if (s.has("胜利") or s.has("失败")) and s.matches(r".*pt", confidence=.75):
                return "动画"
        if self.wait("竞技场结算", standings, 36) == "动画":
            self.tap((664, 1167))
        self.press("关闭竞技场战报", lambda s: s.button("继续", 1030, 1230)
                   if standings(s) == "总计" else None, 36)
        return "已核实战报，使用 1 竞技值"

    def activities(self, tasks):
        self.menu()
        self.press("打开赛事活动", lambda s: event_step(s.hits, tasks[0])[1] if s.menu() else None)
        for task in tasks:
            self.task = task
            def activity(s):
                if s.find("赛事活动", 550, 900) and s.has("返回"):
                    return event_step(s.hits, task)
            label, point = self.wait("活动列表", activity)
            if not point:
                self.note(label)
                continue
            self.tap(point)
            def detail(s):
                if s.find("赛事活动", 550, 900) or not s.find("返回", 1000, 1230):
                    return None
                if any(s.find(name, 0, 380) for name in EVENTS[task]) or (
                        task == "限时打大赛" and s.matches(r".*群英联赛", 0, 380)):
                    return event_step(s.hits, task)[0], s.button("返回", 1000, 1230)
            status, back = self.wait("目标详情", detail, 20)
            self.note(status)
            self.tap(back)
            self.wait("返回活动列表", activity)
        self.tap(self.last.button("返回", 1000, 1200))

    def claim(self):
        self.menu()
        self.tap((360, 1248))
        self.wait("主页", lambda s: "主页" if s.lobby() else None)
        self.tap((654, 816))
        def rewards(s):
            if s.find("任务", 0, 80) and s.has("日常", "主要", "领取期限") and s.matches(".*日常任务.*"):
                x, y = s.button("一键领取")
                return (x, y) if s.frame.getpixel((x-90, y))[1] >= 165 else "无"
        point = self.wait("日常任务", rewards, 22)
        if point == "无":
            return "没有可领取的奖励"
        self.tap(point)
        def received(s):
            if (s.has("获得奖励") or s.has("领取成功")) and s.has("关闭"):
                return s.button("关闭")
            if rewards(s) == "无":
                return "已领取"
        result = self.wait("奖励到账", received)
        if result != "已领取":
            self.tap(result)
        return "已领取日常奖励"

    def run(self, tasks, *, cup="木星杯", target=UNLOCK):
        if (not tasks or set(tasks) - set(TASKS) or cup not in ("木星杯", "月光奖")
                or (LEGEND in tasks and not normalized(target))):
            raise ReadError("请核对任务、日常杯赛和传奇赛名")
        self.note("开始本地队列")
        try:
            for task in (SWEEP, LEGEND):
                if task in tasks:
                    self.task = task
                    self.note(self.daily(task == LEGEND, cup, target.strip()))
            events = [name for name in EVENTS if name in tasks]
            if events:
                self.task = "限时活动"
                self.activities(events)
            if ARENA in tasks:
                self.task = ARENA
                self.note(self.arena())
            if CLAIM in tasks:
                self.task = CLAIM
                self.note(self.claim())
        except Exception as exc:
            self.note(str(exc), "暂停")
            if self.last:
                self.last.frame.save(self.output / "paused.png")
            raise
        self.task = ""
        self.note("所选任务已处理，请查看各项结果", "结束")
