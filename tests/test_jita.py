import copy
import json
from multiprocessing.shared_memory import SharedMemory
import time
import unittest
from unittest.mock import Mock

import test_core
from arc_assistant import jita, training_feed
from arc_assistant.career import preview_plan
from arc_assistant.data import DATA, STATS
from arc_assistant.profiles import load_profile
from arc_assistant.vision import ReadError

LOG = """[12:02:03]【训练】2041
[12:02:03]回合3，体力75，好调
[12:02:03]总值：400，200，300，200，400
[12:02:03]加值：25[1.25,1]√，10，11[2,0]_999，13，14_8
"""


class JitaTest(unittest.TestCase):
    def test_read_only_log(self):
        device = Mock()
        device._call.side_effect = [
            "other;cmd.txt\n2026年01年02日 03时04分05秒.txt\n".encode(), LOG.encode()]
        obs = jita.read_observation(device)
        self.assertEqual((obs.state.turn, obs.state.energy, obs.state.mood), (31, 75, 3))
        self.assertEqual(obs.choice, "speed")
        self.assertIn("历史记录", obs.describe())
        self.assertEqual(device._call.call_count, 2)
        self.assertNotIn("other", str(device._call.call_args))
        device.capture.assert_not_called()
        device.click.assert_not_called()

    def test_reject_partial_unknown_and_ambiguous(self):
        for bad in ("", LOG + "[12:03:04]【训练】2042\n", LOG.replace("75", "101"),
                    LOG.replace("2041", "4041"), LOG.replace("，10，", "，10√，"),
                    LOG.replace("好调", "未知"), LOG.replace("，300，", "，")):
            with self.subTest(bad=bad), self.assertRaises((ReadError, ValueError)):
                jita.last_observation(bad)
        obs = jita.last_observation(LOG.replace("2041", "1000").replace("√", ""))
        self.assertEqual(obs.state.turn, 9)
        self.assertIsNone(obs.choice)

    def test_append_only_preset(self):
        rows = [{"info": "示例", "data": {"初始权重1": "13", "单选框_比赛跑法": 1,
                "uiData": {"技能优先级": {"200022": "1", "200012": "禁用"}, "支援卡": [1, 2]}}},
                {"info": "另一配置", "data": {"uiData": {"技能优先级": {"299999": "1"}}}}]
        before = copy.deepcopy(rows)
        device = Mock()
        device._call.return_value = json.dumps(rows).encode()
        presets = jita.read_presets(device)
        p = load_profile(DATA / "profiles/kyoto-3200-kitasan-front.json")
        plan = preview_plan(p.race, p.style, p)
        output, enabled, review = jita.recommend(presets, 0, p.race, plan)
        self.assertEqual(output[:-1], before)
        self.assertEqual(presets, before)
        data = output[-1]["data"]
        self.assertEqual(data["uiData"]["支援卡"], [1, 2])
        self.assertEqual(data["初始权重1"], "13")
        self.assertEqual(data["单选框_比赛跑法"], 1)
        self.assertEqual(data["单选框_跑法技能"], 3)
        self.assertEqual(data["单选框_距离技能2"], 3)
        priorities = jita.priorities(output[-1])
        self.assertEqual(priorities["202821"], "1")
        for key in ("200022", "200212", "299999", "201602", "201392", "201102"):
            self.assertEqual(priorities[key], "禁用")
        self.assertNotEqual(priorities["200012"], "禁用")
        self.assertIn("磐石之势", review)
        self.assertIn("顺时针○", dict(enabled))
        with self.assertRaises(ReadError):
            jita.recommend(output, 0, p.race, plan)
        with self.assertRaises(ReadError):
            preview_plan(p.race, "late", p)

    def test_bad_preset(self):
        for bad in ([], [{}], [{"info": "示例", "data": {"uiData": {"技能优先级": {"a": "8"}}}}]):
            device = Mock()
            device._call.return_value = json.dumps(bad).encode()
            with self.assertRaises(ReadError):
                jita.read_presets(device)

    def test_filtered_core_is_not_treated_as_unknown_inherited_skill(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.core_skills = ("已过滤",)
        runner.plan.skills = ({"name": "已过滤", "manual_review": True},)
        runner._leave_skills = Mock()
        runner._available = Mock(return_value=False)
        runner._skill_frames = Mock()
        runner.state = runner.vision.home(window.capture(), "home")
        runner._buy_visible_skills(window.capture(), "skills", 100, {})
        runner._skill_frames.assert_not_called()
        self.assertIsNone(runner._skill_draft)


class TrainingFeedTest(unittest.TestCase):
    def setUp(self):
        self.memory = SharedMemory(create=True, size=training_feed.CAPACITY)
        self.addCleanup(self.memory.unlink)
        self.addCleanup(self.memory.close)
        self.runner, self.window, _ = test_core.RunnerTest().runner()
        self.window.identity = "adb:example"
        self.runner.training_map = self.memory.name
        self.state = self.runner.vision.home(self.window.capture(), "home")
        self.snapshot = dict(device=self.window.identity, turn=self.state.turn, energy=self.state.energy,
                             observed_ms=time.time_ns() // 1_000_000, stats=self.state.stats,
                             training={k: dict(gains={s: (50 if k == "speed" else 10) if s == k else 0
                                                      for s in STATS}, failure=0, energy=-15, bond=0,
                                               gauge=0, aptitude_points=0, skill_points=0) for k in STATS})

    def test_real_mapping_skips_tab_scan_but_rechecks_winner(self):
        training_feed.publish(self.memory, self.snapshot)
        winner = self.snapshot["training"]["speed"]
        self.runner.vision.training = Mock(return_value=test_core.Action(
            "speed", "train", "速度", winner["gains"], failure=0))
        self.runner.run(continuous=False)
        self.runner.vision.training.assert_called_once()
        self.assertEqual(self.window.actions, ["training", "commit_speed"])

    def test_rejects_stale_torn_wrong_or_partial_data(self):
        for patch in ({"device": "adb:other"}, {"turn": 33}, {"observed_ms": 1}, {"energy": True},
                      {"stats": dict.fromkeys(STATS, 180)}, {"training": {}}):
            with self.subTest(patch=patch), self.assertRaises(ReadError):
                training_feed.publish(self.memory, {**self.snapshot, **patch})
                training_feed.read_training(self.memory.name, self.window.identity, self.state)
        del self.snapshot["training"]["power"]["failure"]
        training_feed.publish(self.memory, self.snapshot)
        with self.assertRaises(ReadError):
            training_feed.read_training(self.memory.name, self.window.identity, self.state)
        self.memory.buf[training_feed.HEADER.size] ^= 1
        with self.assertRaisesRegex(ReadError, "变化"):
            training_feed.read_training(self.memory.name, self.window.identity, self.state)

    def test_winner_changed_on_fresh_read(self):
        training_feed.publish(self.memory, self.snapshot)
        self.runner._wait = Mock()
        self.runner.vision.training = Mock(return_value=test_core.Action(
            "speed", "train", "速度", self.snapshot["training"]["speed"]["gains"], failure=90))
        with self.assertRaisesRegex(ReadError, "复读"):
            self.runner.run(continuous=False)
        self.assertEqual(self.window.actions, ["training"])
