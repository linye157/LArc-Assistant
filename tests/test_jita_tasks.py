import base64
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from PIL import Image

from arc_assistant import jita
from arc_assistant.data import Race
from arc_assistant.jita_tasks import Candidate, RaceTasks, SWITCHES, best_candidate, event_step
from arc_assistant.session import Session
from arc_assistant.vision import Hit, ReadError
from test_jita_run import panel


def hit(text, x, y):
    return Hit(text, .99, (x, y))


def roster(distance, surface="A"):
    return [hit("选择出赛优俊少女", 128, 170), hit("确定", 360, 1080),
            hit("场地适应性", 96, 551), hit("草地", 219, 551), hit(surface, 270, 551),
            hit("距离适应性", 96, 580), hit("短距离", 219, 580), hit(distance, 270, 580),
            hit("英里", 349, 580), hit("S", 400, 580), hit("跑法适应性", 96, 610),
            hit("29,000", 90, 847), hit("21,000", 224, 847), hit("25,000", 358, 847)]


MENU = [hit("赛事活动", 410, 740), hit("返回", 120, 1110), hit("大师挑战赛", 503, 990)]
TILE = hit("传奇赛事", 202, 993)


@patch("arc_assistant.jita_tasks.time.sleep", lambda _: None)
class TaskTest(unittest.TestCase):
    def setUp(self):
        self.window = Mock()
        self.window.capture.return_value = Image.new("RGB", (720, 1280))
        self.window.stop_requested.return_value = False
        self.tasks = RaceTasks(self.window, lambda: False, Mock())

    def test_high_rating_f_loses_to_s_and_grade_is_reread(self):
        self.tasks.ocr.scan.side_effect = [roster("A"), roster("F"), roster("S"), roster("A"), roster("S")]
        self.assertIn("21,000", self.tasks.select("short", "turf"))
        self.assertEqual(self.window.click.call_args_list,
                         [call((x, 777)) for x in (90, 224, 358, 224)])

    def test_reject_unknown_and_bad_surface_tie_break_by_rating(self):
        bad = [Candidate((0, 0), 30000, d, s) for d, s in [("?", "S"), ("F", "S"), ("S", "D")]]
        with self.assertRaises(ReadError):
            best_candidate(bad)
        self.assertEqual(best_candidate(bad + [Candidate((0, 0), r, "A", "S")
                                              for r in (19000, 24000)]).rating, 24000)

    def test_parent_screen_never_clicked(self):
        self.tasks.ocr.scan.return_value = roster("S") + [hit("选择继承优俊少女", 140, 180)]
        with self.assertRaises(ReadError):
            self.tasks.select("short", "turf")
        self.window.click.assert_not_called()

    def test_changed_grade_on_final_preview_is_not_accepted(self):
        self.tasks.ocr.scan.side_effect = [roster(c) for c in ("A", "A", "S", "F", "F")]
        with self.assertRaisesRegex(ReadError, "复核"):
            self.tasks.select("short", "turf")

    def test_f8_before_tap(self):
        self.tasks.ocr.scan.return_value = roster("A")
        self.window.stop_requested.side_effect = [False, True]
        with self.assertRaisesRegex(ReadError, "停止"):
            self.tasks.select("short", "turf")
        self.window.click.assert_not_called()

    def test_reject_wrong_or_ambiguous_activity_and_localize_completion(self):
        for items in [[], [TILE, TILE], [hit("日常传奇赛", 202, 993)],
                      [TILE, hit("已完成", 208, 912)], [TILE, hit("剩余0次", 205, 954)]]:
            self.assertIsNone(event_step(MENU + items, "限时传奇赛")[1])
        self.assertEqual(event_step(MENU + [TILE, hit("已完成", 500, 900)], "限时传奇赛")[1], TILE.point)
        self.assertEqual(event_step(MENU + [hit("群英联赛", 410, 890)], "限时打大赛")[1], (410, 890))

    def test_slow_transition_no_duplicate_or_entry_submission(self):
        home = [hit("赛事", 90, 180), hit("赛事活动", 500, 922), hit("日常安排", 210, 1080), hit("团队竞技场", 210, 922)]
        detail = [hit("传奇赛事", 95, 180), hit("已完成", 300, 900)]
        self.tasks.ocr.scan.side_effect = [home]*3 + [[]] + [MENU + [TILE]]*3 + [detail]*2
        self.assertIn("跳过", self.tasks.enter("限时传奇赛"))
        self.assertEqual(self.window.click.call_args_list, [call((500, 922)), call(TILE.point)])

    def test_stuck_page_stops_with_one_click(self):
        self.tasks.ocr.scan.return_value = MENU + [TILE]
        with self.assertRaisesRegex(ReadError, "未重复"):
            self.tasks.enter("限时传奇赛")
        self.window.click.assert_called_once_with(TILE.point)
        self.assertLessEqual(self.window.capture.call_count, 10)

    def test_disable_only_active_switch_and_verify(self):
        image = panel()
        for y in (443, 474, 505):
            image.paste((197, 197, 197), (26, y-4, 33, y+4))
        before = image.copy()
        before.paste((0, 82, 217), (12, 439, 21, 447))
        before.paste("white", (26, 439, 33, 447))
        self.tasks.ocr.scan.return_value = [hit(k, 144, 886+i*62) for i, k in enumerate(SWITCHES)]
        self.window.capture.side_effect = [i.resize((720, 1280), Image.Resampling.NEAREST) for i in (before, image)]
        self.tasks.disable()
        self.window.click.assert_called_once_with((46, 886))


class SkillListTest(unittest.TestCase):
    def setUp(self):
        self.race = Race("example", "测试", "阪神", 1400, "turf")
        self.plan = SimpleNamespace(style="pace", skills=[
            {"name": "短兵相接", "style": "pace"}, {"name": "短距离直线○", "distance": "short"},
            {"name": "长距离直线○", "distance": "long"}, {"name": "将军", "manual_review": True}])
        self.rows = [{"info": "原配置", "data": {"uiData": {jita.PRIORITY: {"299999": "1"}},
                                             "多选框_点继承大招": False}}]

    def test_private_list_roundtrip_and_ban_wins(self):
        skills = jita.SkillList(("短兵相接", "胜利射击！", "蓓蕾绽放之时"), ("短距离直线○",), ("胜利射击！",))
        profile = SimpleNamespace(identity="example:rev", race=self.race)
        with tempfile.TemporaryDirectory() as folder, patch.object(jita, "list_path", return_value=Path(folder)/"a.json"):
            jita.save_list(profile, self.plan, skills)
            self.assertEqual(jita.profile_list(profile, self.plan), skills)
            profile.identity = "example:changed"
            with self.assertRaises(ReadError):
                jita.profile_list(profile, self.plan)
        rows, enabled, _ = jita.recommend(self.rows, 0, self.race, self.plan, skills)
        self.assertEqual(enabled, [("短兵相接", "1"), ("蓓蕾绽放之时", "1"), ("短距离直线○", "-1")])
        self.assertTrue(rows[-1]["data"]["多选框_点继承大招"])
        self.assertFalse(self.rows[0]["data"]["多选框_点继承大招"])
        values = jita.priorities(rows[-1])
        for key in ("100101", "299999", "201902"):
            self.assertEqual(values[key], "禁用")

    def test_no_broad_fallback_on_bad_explicit_list(self):
        for name in ("长距离直线○", "将军", "拼写错误", "短兵相接"):
            with self.assertRaises(ReadError):
                jita.recommend(self.rows, 0, self.race, self.plan, jita.SkillList((name,), (), ("短兵相接",)))

    def test_defer_white_fallback_when_gold_is_core(self):
        self.plan.skills[0]["replaces"] = "正面较量"
        self.plan.skills.append({"name": "正面较量", "style": "pace"})
        skills = jita.SkillList(("短兵相接", "正面较量"))
        rows, _, _ = jita.recommend(self.rows, 0, self.race, self.plan, skills)
        self.assertEqual(jita.priorities(rows[-1])["201901"], "1")
        self.assertEqual(jita.priorities(rows[-1])["201902"], "-1")

    def test_draft_filters_race_and_trigger_and_preserves_upgrade_order(self):
        self.plan.skills[0].update(required=True, replaces="正面较量")
        self.plan.skills[1].update(kind="mid_speed")
        self.plan.skills.extend([{"name": "正面较量", "style": "pace"},
                                 {"name": "未知触发", "required": True, "requires_start_count": 3}])
        profile = SimpleNamespace(race=self.race, style="pace", evolutions={})
        draft = jita.suggested_list(profile, self.plan).checked(self.race, self.plan)
        self.assertEqual(draft, jita.SkillList(("短兵相接", "正面较量"), ("短距离直线○",)))

    def test_ld_truncated_read_must_match_digest(self):
        raw = json.dumps(self.rows).encode()
        digest = hashlib.sha256(raw).hexdigest().encode()
        with patch.object(jita, "resolve_adb", return_value="adb.exe"), patch.object(
                jita, "_call", side_effect=[digest, b"YWJj", base64.b64encode(raw)]):
            self.assertEqual(jita.ld_presets(None, 0), self.rows)

    def test_restore_keeps_explicit_limit(self):
        runner = SimpleNamespace(window=Mock(), core_skills=())
        session = Session(runner, "pace")
        session._restore({"id": "test", "skill_list": {"core": ["甲"], "extra": ["乙"], "reserve": 450}},
                         same_turn=False)
        self.assertEqual((runner.core_skills, runner.extra_skills, runner.extra_reserve), (("甲",), ("乙",), 450))
