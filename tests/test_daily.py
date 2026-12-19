"""Exercise actual queue transitions with a simulated screen that advances only on input."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from arc_assistant.daily import DailyQueue, SWEEP, LEGEND, ARENA, CLAIM
from arc_assistant.data import read_json
from arc_assistant.jita_tasks import race_conditions
from arc_assistant.vision import Hit, ReadError


def hit(text, x=360, y=500):
    return Hit(text, .99, (x, y))


MENU = [hit("赛事", 92, 190), hit(ARENA, 212, 922), hit("赛事活动", 499, 922), hit("日常安排", 202, 1083)]
SCHEDULE = [hit("日常安排", 411, 783), hit(SWEEP, 214, 1002), hit("传奇赛事", 508, 1014),
            hit("返回", 132, 1111)]
COURSE = "中山草地1200米（短距离）顺·内"
BACK = hit("返回", 80, 1080)
ITEMS = [hit("选择道具"), hit("请选择道具"), hit("取消"), hit("参赛！", 510, 898)]
QUOTE = ITEMS + [hit("持有"), hit("1/10/1", 410, 848), hit("消耗1", 510, 930)]


class Replay:
    def __init__(self, pages):
        self.pages = pages
        self.index = 0
        self.clicks = []
        self.stopped = False

    def stop_requested(self):
        return self.stopped

    def click(self, point):
        self.clicks.append(point)
        self.index = min(self.index + 1, len(self.pages)-1)

    def capture(self):
        image = Image.new("RGB", (720, 1280), "white")
        if isinstance(self.pages[self.index], tuple):
            x, _ = self.pages[self.index]
            ImageDraw.Draw(image).rectangle((x-65, 664, x+65, 792), outline=(75, 210, 5), width=5)
        return image

    def scan(self, frame):
        page = self.pages[self.index]
        if isinstance(page, tuple):
            return [hit("选择参赛优俊少女", 106, 30), hit(COURSE, 408, 122), hit("适应性", 444, 175),
                    hit("草地", 506, 214), hit("跑法适应性", 405, 305), hit("确定", 360, 1080),
                    hit("29,000", 88, 800), hit("23,000", 224, 800), hit("21,000", 360, 800)]
        return page

    def line(self, image, box):
        if box[0]*720 < 500:
            return [hit("短距离")]
        return [hit(self.pages[self.index][1] if (box[1]+box[3])*640 > 240 else "A")]


@patch("time.sleep", lambda _: None)
class DailyTest(unittest.TestCase):
    def queue(self, pages):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.device = Replay(pages)
        return DailyQueue(self.device, lambda: False, lambda _: None, ocr=self.device, output=Path(folder.name))

    def test_empty_sweep_then_legend_uses_s_over_high_rating_f_and_checks_zero(self):
        title = hit("日常传奇赛事", 86, 29)
        ticket = hit("1/1", 655, 25)
        target = "短途者锦标赛"
        pages = [MENU, SCHEDULE + [hit("0/6", 306, 846)], [title, ticket, hit(target, 360, 793)],
                 [title, ticket, hit(target, 144, 686), hit(COURSE, 500, 650)],
                 [hit("赛事详情"), hit("传奇赛事"), hit(target), hit("取消"), hit(COURSE, 240, 412),
                  hit("参赛！", 512, 1184)],
                 (88, "F"), (88, "F"), (224, "S"),
                 [hit(target+"困难", 380, 90), hit("人气第1"), hit("人气第3"), BACK, hit("继续", 360, 1176)],
                 QUOTE, [hit("查看结果", 254, 1176), hit("前往赛事"), hit("更改战术")],
                 [hit("排名表"), hit("继续", 517, 1180)], [hit("获得奖励"), hit("继续", 360, 1180)],
                 SCHEDULE + [hit("0/1", 600, 846)]]
        q = self.queue(pages)
        q.run([SWEEP, LEGEND], target=target)
        self.assertIn("跳过", str(q.history))
        confirm = self.device.clicks.index((360, 1080))
        self.assertEqual(self.device.clicks[confirm-2:confirm+1],
                         [(88, 730), (224, 730), (360, 1080)])
        self.assertEqual(self.device.clicks.count((510, 898)), 1)
        self.assertEqual(read_json(q.output/"progress.json")["state"], "结束")

    def test_resource_guards(self):
        for page in [QUOTE + [hit("购买宝石")], QUOTE[:-1] + [hit("消耗2")],
                     QUOTE[:-2] + [hit("0/10/1", 410, 848), hit("消耗1")]]:
            q = self.queue([page])
            with self.assertRaises(ReadError):
                q.item_quote(False)
            self.assertFalse(self.device.clicks)
        q = self.queue([ITEMS + [hit("竞技值"), hit("4/5", 310, 836), hit("2/5", 560, 836),
                                 hit("竞技值消耗1", 510, 930)]])
        with self.assertRaises(ReadError):
            q.item_quote(True)
        self.assertFalse(self.device.clicks)

    def test_stalled_after_sweep_submission_no_replay(self):
        q = self.queue([[hit("一键参赛"), hit("取消"), hit("持有"), hit("6/6", 360, 650),
                         hit("6/60/6", 449, 718), hit("消耗6", 516, 852), hit("参赛", 510, 819)]])
        with self.assertRaisesRegex(ReadError, "未重复"):
            q.sweep_finish(6)
        self.assertEqual(self.device.clicks, [(510, 819)])

    def test_return_from_difficulty_after_sweep(self):
        empty = [hit(SWEEP, 85, 28), hit("0/6", 650, 24), BACK]
        q = self.queue([[hit("一键参赛"), hit("取消"), hit("持有"), hit("6/6", 360, 650),
                         hit("6/60/6", 449, 718), hit("消耗6", 516, 852), hit("参赛", 510, 819)],
                        [hit("参赛结果"), hit("关闭", 360, 1180)],
                        empty + [hit("普通"), hit("困难")],
                        empty + [hit("木星杯"), hit("月光奖")], SCHEDULE])
        q.sweep_finish(6)
        self.assertEqual(self.device.clicks[-2:], [BACK.point, BACK.point])

    def test_first_legend_uses_race_instead_of_locked_shortcut_and_claims_trophy(self):
        target = "短途者锦标赛"
        header = hit(target+"困难", 380, 90)
        q = self.queue([[header, hit("人气第1"), hit("人气第3"), BACK, hit("继续", 360, 1176)],
                        QUOTE, [hit("查看结果", 254, 1176), hit("前往赛事", 466, 1176), hit("更改战术")],
                        [header, hit("参赛", 360, 1172)],
                        [hit("获得奖杯！"), hit("初次奖励"), hit("关闭", 360, 918)],
                        [hit("排名表"), hit("继续", 517, 1180)], [hit("获得奖励"), hit("继续", 360, 1180)],
                        SCHEDULE + [hit("0/1", 600, 846)]])
        capture = self.device.capture

        def locked():
            frame = capture()
            if self.device.index == 2:
                ImageDraw.Draw(frame).rectangle((160, 1140, 340, 1200), fill="grey")
            return frame

        self.device.capture = locked
        q.legend_finish(target)
        self.assertEqual(self.device.clicks[2:5], [(466, 1176), (360, 1172), (360, 918)])

    def test_limited_legend_ticket_cost_must_match_counter(self):
        quote = ITEMS + [hit("持有"), hit("3/32/3", 410, 848), hit("消耗1", 511, 930)]
        q = self.queue([quote])
        with self.assertRaises(ReadError):
            q.item_quote(False, limited=2)
        self.assertFalse(self.device.clicks)
        q.item_quote(False, limited=3)
        self.assertEqual(self.device.clicks, [(510, 898)])

    def test_league_logo_and_caption_require_round_between_them(self):
        tiles = [hit("赛事活动", 408, 627), hit("返回", 132, 1111),
                 hit("群英联赛", 511, 718), hit("群英联赛", 508, 845)]
        q = self.queue([MENU, tiles, MENU])
        q.run(["限时打大赛"])
        self.assertNotIn((508, 845), self.device.clicks)
        tiles.append(hit("第1轮进行中", 507, 774))
        q = self.queue([MENU, tiles, [hit("群英联赛", 80, 29), BACK], tiles, MENU])
        q.run(["限时打大赛"])
        self.assertEqual(self.device.clicks, [(499, 922), (508, 845), BACK.point, (132, 1111)])

    def test_stuck_activity_does_not_open_again_or_run_next_task(self):
        q = self.queue([MENU, [hit("赛事活动", 410, 740), hit("返回", 120, 1110), hit("传奇赛事", 202, 993)]])
        with self.assertRaisesRegex(ReadError, "目标详情"):
            q.run(["限时传奇赛", CLAIM])
        self.assertEqual(self.device.clicks, [(499, 922), (202, 993)])
        self.assertEqual(read_json(q.output/"progress.json")["state"], "暂停")
        self.assertTrue((q.output/"paused.png").is_file())

    def test_both_event_tiles_done_or_missing_and_queue_returns(self):
        q = self.queue([MENU, [hit("赛事活动", 410, 740), hit("返回", 120, 1110),
                               hit("传奇赛事", 202, 993), hit("已结束", 202, 940)], MENU])
        q.run(["限时传奇赛", "限时打大赛"])
        self.assertEqual(self.device.clicks, [(499, 922), (120, 1110)])
        self.assertEqual(sum("跳过" in row["message"] for row in q.history), 2)

    def test_wrong_or_missing_selection_stops_before_confirmation(self):
        q = self.queue([(88, "F"), (88, "F"), (88, "F")])
        with self.assertRaisesRegex(ReadError, "选中框"):
            q.preview("short", "turf", race=("short", "turf", 1200))
        self.assertEqual(self.device.clicks, [(88, 730), (224, 730)])

    def test_ambiguous_track_or_stop_before_start(self):
        with self.assertRaises(ReadError):
            race_conditions([hit(COURSE), hit("泥地1600米")], 400, 600)
        q = self.queue([MENU])
        self.device.stopped = True
        with self.assertRaisesRegex(ReadError, "停止"):
            q.run([SWEEP])
        self.assertFalse(self.device.clicks)
