import copy
import unittest

from PIL import Image, ImageDraw
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from arc_assistant.android import AndroidWindow, devices
from arc_assistant.career import Career, career_plan
from arc_assistant.data import DATA, STATS, Race, write_json, load_races, parse_wiki_module, parse_wiki_races, race_matches, read_json
from arc_assistant.events import select_event_effect, validate_event_sections
from arc_assistant.export_run import history
from arc_assistant.planner import (Action, State, make_plans, recommend_skills,
                                   fits_skill, score_actions, upgrade_value)
from arc_assistant.profiles import load_profile
from arc_assistant.runner import Runner
from arc_assistant.session import Session
from arc_assistant.vision import Hit, ReadError, Vision, bar_value, parse_energy, parse_turn, sane_number, template_for, visible_stat


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.scenario = read_json(DATA / "larc.json")
        self.inventory = read_json(DATA / "inventory.example.json")
        self.long = race_matches("有马纪念")[0]
        self.middle = race_matches("凯旋门赏")[0]
        self.plan = make_plans(self.inventory, self.long, self.scenario)[0]
        self.state = State(32, dict(zip(STATS, (640, 310, 480, 380, 460))), 60, 3)

    def test_plan_ownership_and_borrowing(self):
        self.assertTrue(self.plan.ready)
        self.assertIn(self.plan.uma["id"], {u["id"] for u in self.inventory["characters"]})
        self.assertLessEqual(sum(c.get("source") == "borrow" for c in self.plan.deck), 1)
        self.assertLessEqual(sum(p.get("source") == "borrow" for p in self.plan.parents), 1)
        chars = [c["character_id"] for c in self.plan.deck]
        self.assertEqual(len(set(chars)), 6)
        self.assertNotIn(self.plan.uma["character_id"], chars)

    def test_missing_cards_are_not_filled_with_unowned(self):
        data = copy.deepcopy(self.inventory)
        data["supports"] = data["supports"][:3]
        plan = make_plans(data, self.long, self.scenario)[0]
        self.assertEqual(len(plan.deck), 3)
        self.assertFalse(plan.ready)

    def test_masters_profile_increases_speed_priority_without_changing_other_profiles(self):
        from dataclasses import replace

        profile = load_profile(DATA / "profiles" / "kyoto-3200-masters2-satono-late.json")
        self.assertEqual((profile.race.meters, profile.race.turn, profile.race.weather, profile.race.ground),
                         (3200, "顺·外", "晴", "良"))
        career = Career(profile.scenario, profile.character, profile.costume, (), profile.style)
        initial = career_plan(career, profile.race, self.scenario)
        tuned = profile.apply(career, initial, {})
        neutral = replace(tuned, training_bias={})
        self.assertEqual(initial.training_bias, {})
        actions = [Action("speed", "train", "速度", {"speed": 20}, failure=0, energy=-20)]
        self.assertGreater(score_actions(self.state, actions, tuned, self.scenario)[0][0],
                           score_actions(self.state, actions, neutral, self.scenario)[0][0])

    def test_distinct_event_conditions(self):
        snow = race_matches("中山2500雪")[0]
        self.assertEqual(self.long.meters, snow.meters)
        self.assertNotEqual(self.long.weather, snow.weather)
        second = make_plans(self.inventory, self.middle, self.scenario)[0]
        self.assertGreater(self.plan.targets["stamina"], second.targets["stamina"])
        self.assertNotEqual(self.plan.uma["id"], second.uma["id"])

    def test_overseas_ss_and_risky_training_excluded(self):
        actions = [Action("risky", "train", "速度", {"speed": 100}, failure=35),
                   Action("ss", "ss", "群星赛", {"speed": 70}, members=5),
                   Action("rest", "rest", "休息", energy=50)]
        state = State(39, self.state.stats, 10, 3)
        ranks = score_actions(state, actions, self.plan, self.scenario)
        self.assertEqual([r[1].id for r in ranks], ["rest"])

    def test_aptitudes_reserve_mandatory_cost(self):
        state = State(40, self.state.stats, 80, aptitude_points=250,
                      aptitudes={"expedition": 2, "turf": 1, "longchamp": 1})
        turf = Action("turf", "upgrade", "海外草地", meta={"aptitude": "turf", "level": 2})
        bonus = Action("expedition", "upgrade", "海外远征", meta={"aptitude": "expedition", "level": 3})
        self.assertIsNotNone(upgrade_value(turf, state, self.scenario))
        self.assertIsNone(upgrade_value(bonus, state, self.scenario))
        state.aptitude_points = 700
        self.assertIsNone(upgrade_value(bonus, state, self.scenario))  # keep points for the Arc as well
        state.aptitude_points = 1100
        self.assertIsNotNone(upgrade_value(bonus, state, self.scenario))

    def test_preparing_for_departure_values_energy_only_until_the_target(self):
        train = Action("speed", "train", "速度", {"speed": 32}, energy=-20)
        rest = Action("rest", "rest", "休息", energy=50)
        state = State(36, self.state.stats, 45, 4)
        self.assertEqual(score_actions(state, [train, rest], self.plan, self.scenario)[0][1].id, "rest")
        state.energy = 96
        self.assertEqual(score_actions(state, [train, rest], self.plan, self.scenario)[0][1].id, "speed")

    def test_final_training_prioritizes_gains_over_recovering_energy(self):
        state = State(66, dict(zip(STATS, (1497, 752, 974, 1219, 1301))), 47, 4)
        train = Action("power", "train", "力量", {"power": 34, "stamina": 15},
                       failure=1, energy=-20, skill_points=10)
        rest = Action("rest", "rest", "休息", energy=50)
        risky = Action("speed", "train", "速度", {"speed": 99}, failure=15)
        self.assertEqual([row[1].id for row in score_actions(
            state, [train, rest, risky], self.plan, self.scenario, max_failure=8)], ["power", "rest"])

    def test_reserves_final_race_bonus_without_sacrificing_required_aptitudes(self):
        final = self.scenario["mandatory"][-1]
        levels = dict.fromkeys(final["required"], 2)
        levels.update(hopes=1, dream=1)
        state = State(64, self.state.stats, 47, aptitude_points=500, aptitudes=levels)
        boldness = Action("boldness", "upgrade", "胆魄", meta={"aptitude": "boldness", "level": 3})
        hopes = Action("hopes", "upgrade", "希望", meta={"aptitude": "hopes", "level": 2})
        dream = Action("dream", "upgrade", "连霸之梦", meta={"aptitude": "dream", "level": 2})
        self.assertIsNone(upgrade_value(boldness, state, self.scenario))
        self.assertIsNone(upgrade_value(dream, state, self.scenario))
        state.turn = 66
        state.aptitude_points = 349
        self.assertIsNone(upgrade_value(dream, state, self.scenario))
        state.aptitude_points = 350
        ranks = score_actions(state, [boldness, hopes, dream], self.plan, self.scenario)
        self.assertEqual([row[1].id for row in ranks], ["hopes", "dream"])
        state.turn = 67
        state.aptitudes["hopes"] = 2
        state.aptitude_points = 150
        self.assertIsNotNone(upgrade_value(dream, state, self.scenario))

    def test_skill_budget_ignores_invalid_race_and_family(self):
        choices = [
            {"name": "A", "kind": "heal", "cost": 110, "family": "same"},
            {"name": "B", "kind": "heal", "cost": 80, "family": "same"},
            {"name": "C", "kind": "early_late_accel", "distance": "middle", "cost": 10},
            {"name": "D", "kind": "mid_speed", "distance": "long", "cost": 100}
        ]
        result = recommend_skills(choices, set(), 180, self.state, self.plan, self.long)
        self.assertEqual({s["name"] for s in result}, {"B", "D"})

    def test_start_accelerator_requires_three_compatible_opening_triggers(self):
        triggers = [{"name": f"起步{n}", "kind": "green", "cost": 20, "start_trigger": True} for n in range(3)]
        accelerator = {"name": "磐石", "kind": "start", "cost": 35, "strength": 8,
                       "requires_start_count": 3, "start_trigger": True}
        for supports, budget, expected in [(triggers[:2], 200, False), (triggers, 90, False), (triggers, 95, True)]:
            result = recommend_skills([accelerator, *supports], set(), budget, self.state, self.plan, self.long)
            self.assertEqual(any(row["name"] == "磐石" for row in result), expected)

    def test_live_career_prioritizes_the_verified_cards_long_late_skill(self):
        card = {"name": "曼城茶座", "title": "与你共赏的泡沫", "level": 50, "source": "borrow"}
        career = Career("larc", "特别周", "全国第一总大将", (card,), "late")
        long = career_plan(career, self.long, self.scenario)
        middle = career_plan(career, self.middle, self.scenario)
        self.assertEqual(long.deck, career.deck)
        self.assertGreater(long.targets["stamina"], 1120)
        skill = next(s for s in long.skills if s["name"] == "浑然忘我")
        choices = [{**skill, "cost": 180}, {"name": "A", "kind": "heal", "cost": 110}]
        self.assertEqual([r["name"] for r in recommend_skills(
            choices, set(), 180, self.state, long, self.long)], ["浑然忘我"])
        self.assertEqual([r["name"] for r in recommend_skills(
            choices, set(), 180, self.state, middle, self.middle)], ["A"])

    def test_event_selection_uses_observed_stats_and_stops_at_random_outcomes(self):
        choice = select_event_effect(["毅力+10", "耐力+10"], self.state, self.plan, self.scenario, self.long)
        self.assertEqual(choice, 2)
        with self.assertRaisesRegex(ReadError, "分支"):
            select_event_effect(["耐力+10", "分歧1 体力-10"], self.state, self.plan, self.scenario, self.long)

    def test_three_distinct_event_options_are_compared_and_incomplete_effects_pause(self):
        sections = [("第一个", "速度+5"), ("第二个", "速度+15"), ("第三个", "速度+80")]
        self.assertEqual(validate_event_sections(sections, 3), sections)
        self.assertEqual(select_event_effect([e for _, e in sections], self.state, self.plan,
                                             self.scenario, self.long), 3)
        for partial in (sections[:2], [sections[0], sections[0], sections[2]],
                        [*sections[:2], ("第三个", " ")]):
            with self.assertRaisesRegex(ReadError, "3 组"):
                validate_event_sections(partial, 3)

    def test_event_uses_conservative_value_when_numeric_branches_are_complete(self):
        effects = ["分歧1 速度+45 分歧2 速度+1", "速度+10"]
        self.assertEqual(select_event_effect(effects, self.state, self.plan, self.scenario, self.long), 2)


    def test_wiki_resolves_rowspans_and_keeps_track_identity(self):
        html = '<table><tr><td>赛事甲</td><td>G1</td><td rowspan="2">中山</td><td rowspan="2">草地</td>'
        html += '<td>2000</td><td>中距离</td><td>顺</td><td>内</td></tr><tr>'
        html += '<td>赛事乙</td><td>G2</td><td>2500</td><td>长距离</td><td>顺</td><td>内</td></tr></table>'
        found = parse_wiki_races(html, "赛事乙", "https://example.org")
        self.assertEqual((found[0].course, found[0].meters, found[0].surface), ("中山", 2500, "turf"))

    def test_wiki_module_two_step_race_track_join(self):
        fixture = (
            'p.race={\n{id="2021",course_set="10901"},\n}\n'
            'p.race_course_set={\n{id="10901",race_track_id="10009",distance="1200",'
            'ground="1",inout="2",turn="1"},\n}\n'
            'p.text_data_29={\n{index="202101",text="人马锦标赛"},\n}\n'
        )
        result = parse_wiki_module(fixture, "人马锦标赛")
        self.assertEqual((result[0].course, result[0].meters, result[0].turn), ("阪神", 1200, "顺·内"))

    def test_turf_2400_is_middle_and_2500_is_long(self):
        self.assertEqual(self.middle.distance, "middle")
        self.assertEqual(self.long.distance, "long")

    def test_date_ocr_and_conflicting_numeric_token(self):
        self.assertEqual(parse_turn("经典级 ７月前半"), 37)
        self.assertEqual(parse_turn("资深级10月前半"), 67)
        self.assertEqual(parse_turn("新秀级 出道前", 7), 5)
        self.assertIsNone(parse_turn("资深级10月后半"))
        self.assertIsNone(sane_number([Hit("2/5", 0.96, (0, 0))]))
        self.assertEqual(sane_number([Hit("＋２４", 0.95, (0, 0))], signed=True), 24)

    def test_game_numeric_ui_forms(self):
        self.assertEqual(parse_energy([Hit("91/104", 0.96, (0, 0))]), 88)
        self.assertEqual(visible_stat([Hit("A 872 /1710", 0.96, (0, 0))]), 872)
        self.assertEqual(visible_stat([Hit("872", .94, (0, 0)), Hit("/1710", .91, (0, 0))]), 872)
        self.assertIsNone(visible_stat([Hit("/1710", .91, (0, 0))]))

    def test_energy_bar(self):
        img = Image.new("RGB", (100, 20), "#c2cbd1")
        ImageDraw.Draw(img).rectangle((0, 0, 59, 19), fill="#a4da42")
        spec = {"box": [0, 0, 1, 1], "fill": [164, 218, 66], "empty": [194, 203, 209]}
        self.assertEqual(bar_value(img, spec), 60)

    def test_gradient_energy_bar(self):
        full = Image.new("RGB", (100, 20))
        for x in range(full.width):
            ImageDraw.Draw(full).line((x, 0, x, 19), fill=(15 + 2 * x, 224 - x, 255 - 2 * x))
        box = [0, 0, 1, 1]
        spec = {"box": box, "reference": template_for(full, box)}
        partial = full.copy()
        ImageDraw.Draw(partial).rectangle((83, 0, 99, 19), fill="#777777")
        self.assertEqual(bar_value(full, spec), 100)
        self.assertEqual(bar_value(partial, spec), 83)
        self.assertIsNone(bar_value(Image.new("RGB", full.size, "#9f2121"), spec))

    def test_training_uses_the_selected_tabs_failure_region(self):
        class FixedOCR:
            def fields(self, _image, boxes):
                values = {"failure": "19%", "failure_speed": "0%", "gain_speed": "+13"}
                return {k: [Hit(values[k], .99, (0, 0))] for k in boxes if k in values}

        im = Image.new("RGB", (100, 100))
        box = [0, 0, 1, 1]
        fields = {**dict.fromkeys(("gain_" + k for k in STATS), box), "failure": box, "failure_speed": box}
        page = {"fields": fields, "markers": {"active_speed": template_for(im, box)}}
        reader = Vision({"pages": {"training": page}}, FixedOCR())
        self.assertEqual(reader.training(im, "training", "speed", self.state).failure, 0)
        fields.pop("failure_speed")
        self.assertEqual(reader.training(im, "training", "speed", self.state).failure, 19)

    def test_training_rechecks_implausible_secondary_gain(self):
        im = Image.new("RGB", (100, 100))
        marker = [0, 0, 1, 1]
        fields = {"gain_" + key: [index/5, .4, (index+1)/5, .6] for index, key in enumerate(STATS)}
        fields["failure"] = [0, .2, .2, .4]
        profile = {"fields": fields, "signed_gain_fields": True,
                   "markers": {"active_stamina": template_for(im, marker)}}
        class FixedOCR:
            def fields(self, _image, boxes):
                return {"failure": [Hit("0%", .99, (0, 0))]}

            def line(self, _image, box):
                if box[0] == .2:
                    return [Hit("+13", .99, (0, 0))]
                if box[0] == .6:
                    return [Hit("+41" if box[2] == .8 else "+6", .99, (0, 0))]
                return []

        reader = Vision({"pages": {"training": profile}}, FixedOCR())
        state = State(4, dict.fromkeys(STATS, 170), 85)
        action = reader.training(im, "training", "stamina", state)
        self.assertEqual((action.gains["stamina"], action.gains["guts"]), (13, 6))
        self.assertEqual(action.meta["gain_rechecks"], [{"field": "guts", "read": 41, "used": 6}])

    def test_energy_gradient_accepts_changed_width_and_rejects_corrupt_bar(self):
        image = Image.new("RGB", (270, 15), "#777777")
        ImageDraw.Draw(image).rectangle((0, 0, 161, 14), fill="#24ce63")
        spec = {"box": [0, 0, 1, 1], "gradient": True}
        self.assertEqual(bar_value(image, spec), 60)
        ImageDraw.Draw(image).rectangle((40, 0, 100, 14), fill="white")
        self.assertIsNone(bar_value(image, spec))

    def test_home_initial_read_retries_missing_stats_and_requires_fan_count(self):
        class FixedOCR:
            def fields(self, image, boxes):
                values = {**dict.fromkeys(STATS, "381"), "date": "经典级3月上半月",
                          "energy": "60", "fan_requirement": "参赛条件剩", "fans_needed": "236人"}
                return {k: [Hit(v, .99, (0, 0))] for k, v in values.items() if k in boxes and k != "speed"}

            def line(self, image, box):
                return [Hit("643", .99, (0, 0))]

        box = [0, 0, 1, 1]
        fields = dict.fromkeys((*STATS, "date", "energy", "fan_requirement", "fans_needed"), box)
        reader = Vision({"pages": {"home": {"fields": fields}}}, FixedOCR())
        state = reader.home(Image.new("RGB", (100, 100)), "home")
        self.assertEqual((state.stats["speed"], state.fans_needed), (643, 236))
        fields.pop("fans_needed")
        with self.assertRaisesRegex(ReadError, "剩余粉丝"):
            reader.home(Image.new("RGB", (100, 100)), "home")

    def test_ambiguous_pages_are_rejected(self):
        img = Image.new("RGB", (100, 100), "#c2f9b1")
        anchor = template_for(img, [.15, .20, .45, .55])
        spec = {"anchors": [anchor]}
        with self.assertRaisesRegex(ReadError, "多个页面模板同时匹配"):
            Vision({"pages": {"home": spec, "training": spec}}).identify(img)


class TestWindow:
    def __init__(self):
        self.turn = 7
        self.screen = "home"
        self.actions = []
        self.active = STATS[0]
        self.views = 0
        self.stopped = False

    def capture(self):
        image = Image.new("RGB", (360, 600), "white")
        image.info["screen"] = self.screen
        image.info["turn"] = self.turn
        image.info["active"] = self.active
        image.info["views"] = self.views
        return image

    def stop_requested(self):
        return self.stopped

    def click(self, point):
        self.actions.append(point)
        if point == "training":
            self.screen = "training"
        elif point == "back":
            self.screen = "home"
        elif point.startswith("tab_"):
            self.active = point[4:]
            self.views += 1
        elif point.startswith("commit_"):
            self.turn += 1
            self.screen = "home"
        else:
            raise AssertionError(f"Unexpected click {point}")


class TestVision:
    def __init__(self, bad=False):
        self.bad = bad
        self.layout = {}
        self.pages = {"home": {"targets": {"training": {}}}, "training": {}}

    def identify(self, im):
        return im.info["screen"]

    def target(self, im, page, target):
        return target

    def marker(self, im, page, target):
        return target == "active_" + im.info["active"]

    def fields(self, *args):
        return {}

    def number(self, *args):
        return None

    def home(self, im, page, existing=None):
        return State(im.info["turn"], dict.fromkeys(STATS, 170), 95, 3)

    def training(self, im, page, stat, _state):
        failure = 5 if stat == "speed" and self.bad and im.info["views"] >= 5 else 0
        return Action(stat, "train", stat, {stat: 50 if stat == "speed" else 10},
                      failure=failure, energy=-15)


class RunnerTest(unittest.TestCase):
    def runner(self, bad=False):
        scenario = read_json(DATA / "larc.json")
        race = load_races()[0]
        plan = make_plans(read_json(DATA / "inventory.example.json"), race, scenario)[0]
        window = TestWindow()
        messages = []
        runner = Runner(window, TestVision(bad), scenario, plan, race, lambda: False,
                        lambda key, v: messages.append((key, v)), settle=0)
        return runner, window, messages

    def test_ss_rechecks_an_extra_ocr_digit_in_the_stat_gain(self):
        from types import SimpleNamespace

        runner, window, _ = self.runner()
        runner.vision.marker = lambda *args: False
        runner.vision.pages = {"ss": {"fields": {"gain_speed": (.1, .2, .3, .4)}}}
        runner.vision.fields = lambda *args: {"gain_speed": [Hit("+241", .99, (0, 0))]}
        runner.vision.number = lambda image, page, key, fields, low, high, default, signed: (
            sane_number(fields.get(key, ()), low, high, default, signed))
        runner.vision.ocr = SimpleNamespace(line=lambda *args: [Hit("+24", .99, (0, 0))])
        action = runner._read_ss(window.capture(), "ss", 5)
        self.assertEqual(action.gains["speed"], 24)
        self.assertEqual(action.meta["gain_rechecks"], [{"field": "speed", "read": 241, "used": 24}])

    def test_single_turn_scans_five_choices_and_progresses(self):
        runner, window, messages = self.runner()
        runner.run(continuous=False)
        self.assertEqual(window.turn, 8)
        self.assertEqual(window.actions, ["training", "tab_stamina", "tab_power", "tab_guts",
                                         "tab_wisdom", "tab_speed", "commit_speed"])
        self.assertEqual(next(v for k, v in messages if k == "rank")[0][1].id, "speed")
        candidates = next(v for k, v in messages if k == "candidates")
        self.assertEqual({a["id"] for a in candidates["actions"]}, set(STATS))
        decisions = [v for k, v in messages if k == "decision"]
        self.assertEqual([d["action"]["id"] for d in decisions], ["speed"])

    def test_preview_returns_without_committing(self):
        runner, window, messages = self.runner()
        runner.preview()
        self.assertEqual(window.turn, 7)
        self.assertIn("back", window.actions)
        self.assertFalse(any("commit" in click for click in window.actions))
        self.assertTrue(any(key == "rank" for key, _ in messages))

    def test_changed_data_prevents_commit(self):
        runner, window, messages = self.runner(bad=True)
        with self.assertRaisesRegex(ReadError, "执行前复读"):
            runner.run(continuous=False)
        self.assertFalse(any("commit" in click for click in window.actions))
        self.assertFalse(any(k == "decision" for k, _ in messages))

    def test_emergency_stop_prevents_all_clicks(self):
        runner, window, _ = self.runner()
        window.stopped = True
        with self.assertRaises(ReadError):
            runner.run()
        self.assertFalse(window.actions)

    def test_qualification_race_only_opens_when_fans_are_missing(self):
        runner, window, _ = self.runner()
        runner.state = State(29, dict.fromkeys(STATS, 380), 60, fans_needed=236)
        runner._read_stats = lambda *a: runner.state
        runner._click = lambda im, page, target: window.actions.append(target)
        runner._home(window.capture(), "home")
        self.assertEqual(window.actions, ["race_open"])
        self.assertEqual(runner._race_open["name"], "弥生奖")
        with self.assertRaisesRegex(ReadError, "补粉丝赛事仍未完成"):
            runner._home(window.capture(), "home")

    def test_required_skill_is_deferred_until_settlement(self):
        runner, window, _ = self.runner()
        runner.plan.skills = ({"name": "浑然忘我", "required": True, "distance": "long", "style": runner.plan.style},)
        runner.state = State(29, dict.fromkeys(STATS, 380), 60, skill_points=754)
        runner._read_stats = lambda *a: runner.state
        runner._available = lambda im, page, target: target == "skills_open"
        runner._open_training = lambda *a: (window.capture(), "training")
        runner._scan_training = lambda *a: (window.capture(), "training", [Action("speed", "train", "速度", {"speed": 50})])
        runner._click = lambda im, page, target, **kw: window.actions.append(target)
        runner._take = lambda *a, **kw: (window.capture(), "training")
        runner.vision.training = lambda *a: Action("speed", "train", "速度", {"speed": 50})
        runner._home(window.capture(), "home")
        self.assertIn("commit_speed", window.actions)
        self.assertNotIn("skills_open", window.actions)

    def test_skill_confirmation_can_recheck_a_list_previously_scrolled_to_the_bottom(self):
        from types import SimpleNamespace

        runner, window, _ = self.runner()
        runner._skill_batch = {"choices": [{"name": "弯道恢复○"}, {"name": "巅峰之梦"}]}
        bottom = Image.new("RGB", (100, 100), "white")
        top = Image.new("RGB", (100, 100), "orange")
        runner.vision.pages = {"flow_skill_confirm": {}}
        runner.vision.ocr = SimpleNamespace(scan=lambda image, region: [
            Hit("弯道恢复○" if image is top else "巅峰之梦", .99, (0, 0))])
        swipes = []
        window.scroll = lambda point, delta: swipes.append(delta)
        runner._wait = lambda seconds: None
        runner._take = lambda expected: (top, "flow_skill_confirm")
        self.assertIs(runner._check_skill_bundle(bottom, "flow_skill_confirm"), top)
        self.assertGreater(swipes[0], 0)

    def test_bundle_does_not_clear_pending_purchase_when_points_disagree(self):
        runner, window, messages = self.runner()
        runner.state = State(67, dict.fromkeys(STATS, 1000), 60)
        runner._skill_batch = {"choices": [{"name": "长距离直线○", "cost": 60}],
                               "points_before": 100, "remaining": 40}
        with self.assertRaisesRegex(ReadError, "折后价不一致"):
            runner._buy_visible_skills(window.capture(), "skills", 100, {})
        self.assertIsNotNone(runner._skill_batch)
        self.assertFalse(window.actions)
        runner._leave_skills = lambda *a: None
        runner._buy_visible_skills(window.capture(), "skills", 40, {})
        self.assertIsNone(runner._skill_batch)
        self.assertEqual(runner._learned_skills, {"长距离直线○"})
        self.assertTrue(any(tag == "verified" for tag, _ in messages))

    def test_settlement_opens_skill_list_before_finishing(self):
        runner, window, _ = self.runner()
        runner.state = State(67, dict.fromkeys(STATS, 1000), 60)
        runner.vision.number = lambda *a: 1200
        runner._click = lambda im, page, target, **kw: window.actions.append(target)
        runner._take = lambda *a, **kw: (window.capture(), "skills")
        runner._simple_page(window.capture(), "flow_end_review")
        self.assertTrue(runner._settling_skills)
        self.assertEqual(window.actions, ["skills"])

    def test_optional_review_stops_after_skill_purchase_before_finishing(self):
        runner, window, _ = self.runner()
        runner.state = State(67, dict.fromkeys(STATS, 1000), 60)
        runner.review_skills = True
        runner.vision.number = lambda *a: 842
        runner._click = lambda im, page, target, **kw: window.actions.append(target)
        runner._take = lambda *a, **kw: (window.capture(), "skills")
        runner._simple_page(window.capture(), "flow_end_review")
        self.assertEqual(window.actions, ["skills"])
        runner._skills_checked = runner.state.turn
        with self.assertRaisesRegex(ReadError, "核对实际已学技能"):
            runner._simple_page(window.capture(), "flow_end_review")
        self.assertEqual(window.actions, ["skills"])

    def test_skill_confirmation_rejects_a_different_name(self):
        runner, window, _ = self.runner()
        runner._skill_purchase = ("浑然忘我", 797)
        runner.vision.text = Vision.text
        runner.vision.fields = lambda *a: {"name": [Hit("其他技能", .99, (0, 0))]}
        with self.assertRaisesRegex(ReadError, "技能确认名称与计划不一致"):
            runner._simple_page(window.capture(), "flow_skill_confirm")
        self.assertFalse(window.actions)

    def test_skill_list_end_ignores_animation_outside_scrollbar(self):
        runner, window, _ = self.runner()
        runner.vision.pages["skills"] = {"regions": {"list": [0, 0, 1, 1], "scrollbar": [.9, 0, 1, 1]}}
        before = Image.new("RGB", (100, 100), "white")
        after = before.copy()
        ImageDraw.Draw(after).rectangle((0, 0, 80, 80), fill="red")
        window.scroll = lambda *a: None
        runner._take = lambda *a, **kw: (after, "skills")
        self.assertEqual(len(list(runner._skill_frames(before, "skills", 1))), 1)

    def test_race_name_mismatch_prevents_entry(self):
        runner, window, _ = self.runner()
        runner._race_open = {"aliases": ["弥生奖"]}
        runner.vision.pages["race"] = {"fields": {"selected_name": [0, 0, 1, 1]}}
        runner.vision.fields = lambda *a: {"selected_name": [Hit("其他赛事", .99, (0, 0))]}
        runner.vision.text = Vision.text
        runner.vision.marker = lambda *a: True
        runner._click_named = lambda *a: None
        runner._take = lambda *a, **kw: (window.capture(), "race")
        with self.assertRaisesRegex(ReadError, "选中赛事名称与计划不一致"):
            runner._race(window.capture(), "race")
        self.assertFalse(window.actions)

    def test_race_fallback_confirms_exact_narrow_banner_name(self):
        for turn, name, alias, extra in ((12, "出道战", "初级新人战", "KYOTO"),
                                          (29, "弥生奖", "弥生奖", "NAKA AKATAM")):
            with self.subTest(name=name):
                runner, window, _ = self.runner()
                runner._race_open = {"turn": turn, "name": name, "aliases": [alias]}
                runner._race_selected = True
                narrow = [.6, .22, .8, .29]
                runner.vision.pages["race"] = {"fields": {"selected_name": [0, 0, 1, 1],
                                                           "debut_selected_name": narrow}}
                runner.vision.fields = lambda *a: {"selected_name": [Hit(f"{alias} {extra}", .99, (0, 0))]}
                runner.vision.text = Vision.text
                runner.vision.ocr = type("RaceOCR", (), {"scan": lambda _, im, box: [
                    Hit(alias if box == narrow else "其他赛事", .99, (0, 0))]})()
                runner._take = lambda *a, **kw: (window.capture(), "race")
                runner._click = lambda im, page, target, **kw: window.actions.append(target)
                runner._expect_next = lambda *a, **kw: None
                runner._race(window.capture(), "race")
                self.assertEqual(window.actions, ["enter"])
                runner.vision.ocr.scan = lambda *a: [Hit("其他赛事", .99, (0, 0))]
                with self.assertRaisesRegex(ReadError, "选中赛事名称与计划不一致"):
                    runner._race(window.capture(), "race")
                self.assertEqual(window.actions, ["enter"])

    def test_aptitude_upgrade_waits_for_the_correct_result(self):
        for aptitude, level, expected in (
            ("expedition", 2, {"flow_apt_reward"}),
            ("expedition", 3, {"aptitude"}),
            ("dream", 2, {"aptitude", "flow_apt_reward"}),
        ):
            with self.subTest(aptitude=aptitude, level=level):
                runner, window, _ = self.runner()
                runner._pending_upgrade = (aptitude, level, 730)
                runner.vision.layout["flow"] = {"flow_apt_confirm": [{"target": "next", "timeout": 15}]}
                runner._available = lambda *a: True
                runner._click = lambda *a, **kw: None
                observed = []
                runner._take = lambda pages, **kw: (observed.append(pages) or window.capture(), next(iter(pages)))
                runner._simple_page(window.capture(), "flow_apt_confirm")
                self.assertEqual(observed, [expected])

    def test_home_transition_waits_for_readable_stats(self):
        runner, window, _ = self.runner()
        original = runner.vision.home
        attempts = []
        def home(*args):
            attempts.append(1)
            if len(attempts) == 1:
                raise ReadError("体力条仍在动画中")
            return original(*args)
        runner.vision.home = home
        runner._wait = lambda *a: None
        _, page = runner._take({"home"})
        self.assertEqual(page, "home")
        self.assertEqual(len(attempts), 2)
        self.assertFalse(window.actions)


class ExportRunTest(unittest.TestCase):
    def test_history_distinguishes_observations_from_logged_choices(self):
        rows = [("log:1", "STATE {'turn': 29, 'energy': 60}"),
                ("log:2", "为下个剧本目标补足粉丝：弥生奖（还差 236）"),
                ("log:3", "事件 比赛胜利！ · 选择 1：体力+10"),
                ("log:4", "第2年 3月后半 · 群星赛 · SS 5人")]
        observed, race, event = list(history(rows, 29))
        self.assertEqual(observed["type"], "state")
        self.assertEqual((race["type"], race["data"]["fans_needed"]), ("logged_choice", 236))
        self.assertEqual((event["observed_turn"], event["data"]["chosen_option"]), (29, 1))


class RaceProfileTest(unittest.TestCase):
    def test_profile_retains_nonexecutable_start_dependency_and_applies_targets(self):
        profile = load_profile(DATA / "profiles" / "kyoto-3200-kitasan-front.json")
        career = Career("larc", "北部玄驹", "满愿终舞花", (), "front")
        scenario = read_json(DATA / "larc.json")
        plan = profile.apply(career, career_plan(career, profile.race, scenario), {})
        self.assertEqual(plan.targets["stamina"], 1300)
        skill = next(row for row in plan.skills if row["name"] == "磐石之势")
        self.assertEqual(skill["requires_start_count"], 3)
        self.assertFalse(skill["start_trigger"])
        other = Career("larc", "里见光钻", "", (), "front")
        with self.assertRaisesRegex(ReadError, "与当前局不符"):
            profile.apply(other, plan, {})

    def test_milestone_is_validated_and_only_changes_pre_deadline_ranking_below_target(self):
        from dataclasses import replace

        raw = read_json(DATA / "profiles" / "kyoto-3200-kitasan-front.json")
        raw["training_milestones"] = [{"stat": "stamina", "target": 315, "from_turn": 22, "before_turn": 34, "bonus": 2.8}]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            write_json(path, raw)
            profile = load_profile(path)
            data = dict(raw["training_milestones"][0], target=9999)
            write_json(path, {**raw, "training_milestones": [data]})
            with self.assertRaisesRegex(ValueError, "training_milestones"):
                load_profile(path)
        career = Career("larc", "北部玄驹", "满愿终舞花", (), "front")
        scenario = read_json(DATA / "larc.json")
        plan = profile.apply(career, career_plan(career, profile.race, scenario), {})
        original = replace(plan, training_milestones=())
        safe = Action("stamina", "train", "stamina", {"stamina": 25})
        unsafe = Action("unsafe", "train", "unsafe", {"stamina": 100}, failure=12)
        for turn, stamina, expect_change in ((21, 230, False), (22, 230, True), (33, 230, True), (34, 230, False), (33, 315, False)):
            state = State(turn, {**dict.fromkeys(STATS, 300), "stamina": stamina}, 70, 3)
            result = score_actions(state, [safe, unsafe], plan, scenario, 8)
            baseline = score_actions(state, [safe, unsafe], original, scenario, 8)
            self.assertEqual([row[1].id for row in result], ["stamina"])
            self.assertEqual(result[0][0] > baseline[0][0], expect_change)

    def test_profile_rejects_contradictory_start_trigger_metadata(self):
        raw = read_json(DATA / "profiles" / "kyoto-3200-kitasan-front.json")
        raw["skills"][0]["requires_start_count"] = 2
        with TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            write_json(path, raw)
            with self.assertRaisesRegex(ValueError, "次数与代码矛盾"):
                load_profile(path)


class AndroidAndResumeTest(unittest.TestCase):
    def test_adb_devices_and_scaled_click(self):
        with patch("arc_assistant.android._call", return_value=b"List of devices attached\nemulator-5554          device product:x\nfoo\toffline\n"):
            self.assertEqual(devices("adb"), {"emulator-5554": "device", "foo": "offline"})
        with patch("arc_assistant.android.resolve_adb", return_value="adb"), patch(
                "arc_assistant.android.devices", return_value={"emulator-5554": "device", "phone": "device"}):
            window = AndroidWindow(None)
        window._input_size = (720, 1280)
        window._frame_size = (649, 1153)
        window.stop_requested = lambda: False
        trace = []
        window._call = lambda *args: trace.append(args)
        window.click((324, 576))
        self.assertEqual(trace, [("shell", "input", "tap", "360", "640")])

    def test_race_conditions_and_course_specific_acceleration(self):
        race = Race("custom", "试跑", "中山赛道", 2500, "turf", "顺时针", "冬季", "晴天", "路况不佳")
        self.assertEqual((race.course, race.turn, race.season, race.weather, race.ground),
                         ("中山", "顺", "冬", "晴", "不良"))
        skill = {"tracks": [["中山", 2500, "turf"]], "style": "late"}
        self.assertTrue(fits_skill(skill, race, "late"))
        self.assertFalse(fits_skill(skill, race_matches("天王奖春")[0], "late"))
        self.assertFalse(fits_skill(skill, race, "front"))
        self.assertTrue(fits_skill({"turn": "顺"}, race_matches("天王奖春")[0], "late"))

    def test_explicit_profile_refresh_preserves_same_career_checkpoint(self):
        from dataclasses import asdict
        from arc_assistant.session import screen_signature

        profile = load_profile(DATA / "profiles" / "kyoto-3200-satono-late.json")
        window = TestWindow()
        window.identity, window.screen = "emulator-test", "event"
        seen = []
        runner = Runner(window, TestVision(), read_json(DATA / "larc.json"), None, profile.race,
                        lambda: False, lambda tag, value: seen.append((tag, value)))
        career = Career(profile.scenario, profile.character, profile.costume, (), profile.style)
        original_profile = profile.id + ":old"
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / "current.json"
            checkpoint = {"id": "old", "page": "event", "status": "paused", "device": window.identity,
                          "style": profile.style, "profile": original_profile, "targets": profile.targets,
                          "evolutions": profile.evolutions,
                          "race": asdict(profile.race), "career": asdict(career),
                          "signature": screen_signature(window.capture()),
                          "state": asdict(runner.vision.home(window.capture(), "home")),
                          "runtime": {"_pending_turn": 7}}
            write_json(manifest, checkpoint)
            with self.assertRaisesRegex(ReadError, "续跑方案与断点不同"):
                Session(runner, profile.style, manifest, profile=profile).prepare(resume=True)
            session = Session(runner, profile.style, manifest, profile=profile)
            self.assertEqual(session.prepare(resume=True, refresh_profile=True), "event")
            self.assertEqual(session.directory, Path(directory) / "old")
            self.assertEqual(runner._pending_turn, 7)
            session_record = next(data for tag, data in seen if tag == "session")
            self.assertEqual(session_record["previous_profile"], original_profile)
            checkpoint["runtime"]["_skill_batch"] = {"remaining": 100}
            write_json(manifest, checkpoint)
            with self.assertRaisesRegex(ReadError, "续跑方案与断点不同"):
                Session(runner, profile.style, manifest, profile=profile).prepare(resume=True, refresh_profile=True)
        self.assertFalse(window.actions)

    def test_deck_identity_accepts_confirmed_card_ocr_alias_only_for_its_exact_title(self):
        from arc_assistant.session import deck_signature

        card = {"name": "万籁争鸣", "title": "大地与我们的合奏", "level": 50, "source": "borrow"}
        def signature(**overrides):
            return deck_signature(Career("larc", "里见光钻", "示例服装", ({**card, **overrides},), "late"))

        self.assertEqual(signature(), signature(name="万赖筝鸣"))
        self.assertNotEqual(signature(), signature(name="万赖筝鸣", title="其他协助卡"))
        self.assertNotEqual(signature(), signature(name="万赖筝鸣", source="own"))
        self.assertNotEqual(signature(), signature(name="其他角色"))

    def test_deck_identity_accepts_only_the_confirmed_ruby_title_variant(self):
        from arc_assistant.session import deck_signature

        card = {"name": "第一红宝", "title": "啊，华丽一族", "level": 35, "source": "own"}

        def signature(**overrides):
            return deck_signature(Career("larc", "青竹回忆", "示例服装", ({**card, **overrides},), "late"))

        for variant in ("［啊，华 华丽一族", "啊，华丽一族了"):
            self.assertEqual(signature(), signature(title=variant))
            self.assertNotEqual(signature(), signature(title=variant, name="其他角色"))
            self.assertNotEqual(signature(), signature(title=variant, level=50))
            self.assertNotEqual(signature(), signature(title=variant, source="borrow"))
        self.assertNotEqual(signature(), signature(title="其他协助卡"))

    def test_deck_identity_accepts_lamone_ocr_alias_only_for_the_observed_title(self):
        from arc_assistant.session import deck_signature

        card = {"name": "目白拉莫娜", "title": "璨烂", "level": 50, "source": "own"}

        def signature(**overrides):
            return deck_signature(Career("larc", "青竹回忆", "示例服装", ({**card, **overrides},), "late"))

        for variant in ("目日拉莫娜", "日日拉臭娜", "自白拉莫娜"):
            self.assertEqual(signature(), signature(name=variant))
            self.assertNotEqual(signature(), signature(name=variant, title="其他协助卡"))
            self.assertNotEqual(signature(), signature(name=variant, level=45))
            self.assertNotEqual(signature(), signature(name=variant, source="borrow"))

    def test_deck_identity_normalizes_only_the_observed_urara_pairs(self):
        from arc_assistant.session import deck_signature

        card = {"name": "春乌拉拉", "title": "乌~的休息日", "level": 50, "source": "own"}

        def signature(**overrides):
            return deck_signature(Career("larc", "西野花", "示例服装", ({**card, **overrides},), "pace"))

        for name, title in (("春乌拉拉", "乌拉拉~的休息日"), ("春乌拉拉", "乌拉~的休息日"),
                            ("春乌拉拉", "马拉拉~的休息日"),
                            ("春乌拉", "乌~的休息日"), ("春乌拉荘", "乌荘的休息日"),
                            ("春乌拉荘", "乌拉的休息日"), ("春乌拉荘", "乌~的休息日"),
                            ("春马拉拉", "乌荘~的休息日］")):
            self.assertEqual(signature(), signature(name=name, title=title))
            self.assertNotEqual(signature(), signature(name=name, title="其他协助卡"))
            self.assertNotEqual(signature(), signature(name=name, title=title, level=45))
            self.assertNotEqual(signature(), signature(name=name, title=title, source="borrow"))
        self.assertNotEqual(signature(), signature(name="其他角色", title="乌荘的休息日"))

    def test_skill_draft_recovery_requires_a_consistent_balance_sequence(self):
        import json
        runner = Runner(TestWindow(), TestVision(), {}, None, load_races()[0], lambda: False, lambda *a: None)
        runner.state = State(67, dict.fromkeys(STATS, 1000), 60)
        with TemporaryDirectory() as directory:
            session = Session(runner, "late", Path(directory) / "current.json")
            session.directory = Path(directory)
            rows = [{"type": "skill_plan", "data": {"points": 100, "selected": [
                {"name": "测试技能", "cost": 30}]}}, {"type": "decision", "data": {
                "kind": "skill_selection", "skill": "测试技能", "cost": 30, "points_after": 70}}]
            journal = session.directory / "decisions.jsonl"
            def write_rows():
                journal.write_text("\n".join(json.dumps({**row, "observed_turn": 67}) for row in rows),
                                   encoding="utf-8")
            write_rows()
            self.assertEqual(session._recover_skill_draft()["picked"], ["测试技能"])
            rows[1]["data"]["points_after"] = 71
            write_rows()
            self.assertIsNone(session._recover_skill_draft())

    def test_newly_calibrated_event_requires_matching_pending_action_and_frame(self):
        from dataclasses import asdict
        from arc_assistant.session import screen_signature

        profile = load_profile(DATA / "profiles" / "kyoto-3200-satono-late.json")
        scenario = read_json(DATA / "larc.json")
        window = TestWindow()
        window.identity, window.screen = "emulator-test", "event"
        vision = TestVision()
        vision.identify = lambda im: "event_3"
        runner = Runner(window, vision, scenario, None, profile.race, lambda: False, lambda *a: None)
        career = Career(profile.scenario, profile.character, profile.costume, (), profile.style)
        frame = window.capture()
        state = vision.home(frame, "home")
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / "current.json"
            saved = {"id": "old", "page": None, "status": "paused", "device": window.identity,
                     "style": profile.style, "profile": profile.identity, "targets": profile.targets,
                     "race": asdict(profile.race), "career": asdict(career), "state": asdict(state),
                     "runtime": {"_pending_turn": state.turn}, "signature": screen_signature(frame)}
            write_json(manifest, saved)
            self.assertEqual(Session(runner, profile.style, manifest, profile=profile).prepare(resume=True), "event_3")
            for incorrect in ({"runtime": {}}, {"signature": screen_signature(Image.new("RGB", frame.size, "black"))}):
                write_json(manifest, {**saved, **incorrect})
                with self.assertRaisesRegex(ReadError, "中断画面和当前页面不一致"):
                    Session(runner, profile.style, manifest, profile=profile).prepare(resume=True)
        self.assertFalse(window.actions)

    def test_newly_calibrated_win_requires_matching_frame_and_pending_representative_race(self):
        from dataclasses import asdict
        from arc_assistant.session import screen_signature

        profile = load_profile(DATA / "profiles" / "kyoto-3200-satono-late.json")
        scenario = read_json(DATA / "larc.json")
        window = TestWindow()
        window.identity = "emulator-test"
        vision = TestVision()
        vision.identify = lambda im: "flow_race_rank"
        runner = Runner(window, vision, scenario, None, profile.race, lambda: False, lambda *a: None)
        career = Career(profile.scenario, profile.character, profile.costume, (), profile.style)
        frame = window.capture()
        state = vision.home(frame, "home")
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / "current.json"
            runtime = {"_pending_turn": state.turn, "_representative_race": True}
            saved = {"id": "old", "page": None, "status": "paused", "device": window.identity,
                     "style": profile.style, "profile": profile.identity, "targets": profile.targets,
                     "race": asdict(profile.race), "career": asdict(career), "state": asdict(state),
                     "runtime": runtime, "signature": screen_signature(frame)}
            for incorrect in ({"runtime": {"_pending_turn": state.turn}},
                              {"runtime": {**runtime, "_pending_turn": state.turn - 1}},
                              {"signature": screen_signature(Image.new("RGB", frame.size, "black"))}):
                write_json(manifest, {**saved, **incorrect})
                with self.assertRaisesRegex(ReadError, "中断画面和当前页面不一致"):
                    Session(runner, profile.style, manifest, profile=profile).prepare(resume=True)
            write_json(manifest, saved)
            self.assertEqual(Session(runner, profile.style, manifest, profile=profile).prepare(resume=True),
                             "flow_race_rank")
            self.assertTrue(runner._representative_race)
            self.assertEqual(runner._pending_turn, state.turn)
        self.assertFalse(window.actions)

    def test_tall_race_details_resume_requires_selected_race_and_exact_title(self):
        from dataclasses import asdict

        profile = load_profile(DATA / "profiles" / "kyoto-3200-satono-late.json")
        window = TestWindow()
        window.identity = "emulator-test"
        window.screen, window.turn = "flow_represent_confirm", 65
        vision = TestVision()
        vision.ocr = type("RaceOCR", (), {"scan": lambda *_: [Hit("福伊锦标", .96, (0, 0))]})()
        runner = Runner(window, vision, read_json(DATA / "larc.json"), None,
                        profile.race, lambda: False, lambda *a: None)
        career = Career(profile.scenario, profile.character, profile.costume, (), profile.style)
        state = vision.home(window.capture(), "home")
        race = {"turn": 65, "name": "福伊锦标", "aliases": ["福伊锦标"]}
        runtime = {"_race_open": race, "_race_selected": True}
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / "current.json"
            saved = {"id": "old", "page": "race", "status": "paused", "device": window.identity,
                     "style": profile.style, "profile": profile.identity, "targets": profile.targets,
                     "race": asdict(profile.race), "career": asdict(career), "state": asdict(state),
                     "runtime": runtime}
            for incorrect in ({**runtime, "_race_selected": False},
                              {**runtime, "_representative_race": True},
                              {**runtime, "_race_open": {**race, "turn": 67}},
                              {**runtime, "_race_open": {**race, "aliases": ["凯旋门奖"]}}):
                write_json(manifest, {**saved, "runtime": incorrect})
                with self.assertRaisesRegex(ReadError, "中断画面和当前页面不一致"):
                    Session(runner, profile.style, manifest, profile=profile).prepare(resume=True)
            write_json(manifest, saved)
            self.assertEqual(Session(runner, profile.style, manifest, profile=profile).prepare(resume=True),
                             "flow_represent_confirm")
            self.assertTrue(runner._race_selected)
            self.assertEqual(runner._race_open, race)
        self.assertFalse(window.actions)

    def test_mid_flow_resume_refuses_a_different_image(self):
        window = TestWindow()
        window.identity = "emulator-test"
        runner = Runner(window, TestVision(), {}, None, load_races()[0], lambda: False, lambda *a: None)
        window.screen = "event"
        from dataclasses import asdict
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "old").mkdir()
            Image.new("RGB", (360, 600), "black").save(root / "old" / "last-frame.png")
            manifest = root / "current.json"
            write_json(manifest, {"id": "old", "page": "event", "status": "paused", "device": window.identity,
                                  "style": "late", "image": "last-frame.png", "race": asdict(runner.race)})
            with self.assertRaisesRegex(ReadError, "中断画面和当前页面不一致"):
                Session(runner, "late", manifest).prepare(resume=True)
        self.assertFalse(window.actions)


if __name__ == "__main__":
    unittest.main()
