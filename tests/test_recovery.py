import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from arc_assistant.data import DATA, STATS, read_json
from arc_assistant.events import effect_signature
from arc_assistant.evolutions import (EVOLUTION_CONFIRM, EVOLUTION_SELECT, EvolutionRow,
                                      evolution_pairs, read_evolution_rows)
from arc_assistant.planner import State, recommend_skills
from arc_assistant.vision import Hit, ReadError, Vision, template_for
import test_core


class RecoveryTests(unittest.TestCase):
    def test_catalog_checks_all_labels_then_scores_in_screen_order(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.state = State(20, dict.fromkeys(STATS, 200), 50)
        rule = {'source': 'https://example.org/events', 'outcomes': {'第二项': '速度+30', '第一项': '速度+5'}}
        runner.vision.pages['event'] = {'regions': {'options': [0, 0, 1, 1]}}
        visible = [Hit('第二项', .99, (30, 60)), Hit('第一项', .99, (30, 20))]
        runner.vision.ocr = Mock()
        runner.vision.ocr.scan.return_value = visible
        runner._click_named = Mock()
        runner._reject_unchanged = Mock()
        runner._event_from_catalog(window.capture(), 'event', '测试事件', rule)
        self.assertEqual(runner._click_named.call_args.args[2], ('第二项',))
        self.assertEqual(runner._click_named.call_args.kwargs['decision']['chosen_option'], 2)
        visible.pop()
        with self.assertRaisesRegex(ReadError, '实际选项与已备资料不一致'):
            runner._event_from_catalog(window.capture(), 'event', '测试事件', rule)
        self.assertEqual(runner._click_named.call_count, 1)

    def test_evolution_rechecks_both_choices_then_confirms_only_the_planned_pairs(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.state = State(67, dict.fromkeys(STATS, 1000), 90)
        runner._settling_skills = True
        runner.plan.evolutions.update({'原技能甲': '进化甲', '原技能乙': '进化乙'})
        runner._learned_skills = {'原技能甲', '原技能乙'}
        start = [EvolutionRow('原技能甲', '进化甲', (25, 60), False),
                 EvolutionRow('原技能乙', '进化乙', (25, 160), False)]
        first = [replace(start[0], selected=True), start[1]]
        selected = [replace(row, selected=True) for row in start]
        confirmed = [replace(row, radio=None) for row in selected]
        window.click = window.actions.append
        runner._take = Mock(return_value=(window.capture(), EVOLUTION_SELECT))
        runner._expect_next = Mock()
        runner._click = Mock()
        with patch('arc_assistant.runner.read_evolution_rows', return_value=confirmed):
            with self.assertRaisesRegex(ReadError, '确认页与程序已核实'):
                runner._evolve_skills(window.capture(), EVOLUTION_CONFIRM)
        with patch('arc_assistant.runner.read_evolution_rows', side_effect=[start, start, first, selected, confirmed]), patch(
                'arc_assistant.runner.enabled_evolution_submit', return_value=(40, 200)):
            runner._evolve_skills(window.capture(), EVOLUTION_SELECT)
            runner._evolve_skills(window.capture(), EVOLUTION_CONFIRM)
        self.assertEqual(window.actions, [(25, 60), (25, 160), (40, 200)])
        self.assertEqual(runner._click.call_args.kwargs['decision']['choices'], ['进化甲', '进化乙'])
        self.assertIsNone(runner._evolution_pending)
        runner._expect_next.assert_called_with(timeout=32, skip=(EVOLUTION_CONFIRM,))
        with patch('arc_assistant.runner.read_evolution_rows', return_value=[replace(start[0], name='其他进化')]):
            with self.assertRaisesRegex(ReadError, '不在本局已学技能和方案规则中'):
                runner._evolve_skills(window.capture(), EVOLUTION_SELECT)
        self.assertEqual(len(window.actions), 3)

    def test_evolution_does_not_repeat_click_or_submit_if_radio_stays_unselected(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.state = State(67, dict.fromkeys(STATS, 1000), 90)
        runner._settling_skills = True
        runner.plan.evolutions['原技能'] = '进化技能'
        runner._learned_skills = {'原技能'}
        window.click = window.actions.append
        runner._take = Mock(return_value=(window.capture(), EVOLUTION_SELECT))
        runner._wait = Mock()
        runner._expect_next = Mock()
        with patch('arc_assistant.runner.read_evolution_rows', return_value=[
                EvolutionRow('原技能', '进化技能', (25, 60), False)]):
            with self.assertRaisesRegex(ReadError, '未核实技能进化的选中状态'):
                runner._evolve_skills(window.capture(), EVOLUTION_SELECT)
        self.assertEqual(window.actions, [(25, 60)])
        self.assertEqual(runner._take.call_count, 4)
        runner._expect_next.assert_not_called()

    def test_outside_overtake_upgrade_shares_family_and_recovers_existing_draft(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.state = State(67, dict.fromkeys(STATS, 900), 40)
        entries = {entry['name']: entry for entry in read_json(DATA / 'skills.json')}
        upgrade, base = '登天之龙', '准备外道超越'
        catalog = {name: entries[name] for name in (upgrade, base)}
        offers = [{**catalog[name], 'cost': 100} for name in (upgrade, base)]
        self.assertEqual(entries[upgrade]['replaces'], base)
        self.assertEqual(len(recommend_skills(offers, set(), 250, runner.state, runner.plan, runner.race)), 1)

        image = window.capture()
        runner._skill_draft = {'choices': offers, 'points_before': 250, 'remaining': 150, 'picked': [upgrade]}
        runner._skill_frames = lambda *_: [image]
        runner.vision.visible_skills = Mock(return_value=[])
        runner._skill_row_is_acquired = Mock(return_value=False)
        runner._click = Mock()
        with self.assertRaisesRegex(ReadError, '没有重新定位全部待选技能'):
            runner._continue_skill_draft(image, 'skills', catalog)
        runner._click.assert_not_called()
        runner._skill_row_is_acquired.return_value = True
        runner._continue_skill_draft(image, 'skills', catalog)
        self.assertEqual([entry['name'] for entry in runner._skill_batch['choices']], [upgrade])
        self.assertEqual(runner._skill_batch['remaining'], 150)
        runner._click.assert_called_once_with(image, 'skills', 'confirm')

    def test_straight_speed_upgrade_is_not_planned_alongside_its_base(self):
        runner, _, _ = test_core.RunnerTest().runner()
        state = State(67, dict.fromkeys(STATS, 900), 40)
        catalog = {entry['name']: entry for entry in read_json(DATA / 'skills.json')}
        base, upgrade = catalog['直线能手'], catalog['迅疾如风']
        self.assertEqual(upgrade['replaces'], base['name'])
        offers = [{**base, 'cost': 119}, {**upgrade, 'cost': 289}]
        self.assertEqual(len(recommend_skills(offers, set(), 500, state, runner.plan, runner.race)), 1)

    def test_rank_popup_requires_a_race_context(self):
        runner, window, _ = test_core.RunnerTest().runner()
        for page in ('flow_race_rank', 'flow_race_rank_other'):
            with self.assertRaisesRegex(ReadError, '没有对应的局内赛事'):
                runner._simple_page(window.capture(), page)
        self.assertFalse(window.actions)

    def test_event_scroll_match_preserves_effect_signs(self):
        self.assertNotEqual(effect_signature('体力+10'), effect_signature('体力−10'))
        self.assertEqual(effect_signature('体力 ＋１０'), effect_signature('体力+10'))

    def test_tall_event_preserves_middle_option_when_scrolling(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.state = State(7, dict.fromkeys(STATS, 120), 49)
        page, effects_page = 'event_3', 'flow_event_effects_tall'
        snapshot = window.capture()
        runner.vision.pages[page] = {'regions': {'options': [0, 0, .9, 1]}, 'targets': {
            'choice_1': {}, 'choice_2': {}, 'choice_3': {}, 'effects': {}}}
        runner.vision.pages[effects_page] = {'regions': {'effects': [0, 0, .9, 1], 'scrollbar': [.9, 0, 1, 1]}}

        def frame(first, last):
            image = Image.new('RGB', (120, 200), 'white')
            ImageDraw.Draw(image).rectangle((108, first, 119, last), fill=(125, 120, 142))
            return image

        top, middle, end = frame(4, 120), frame(34, 150), frame(80, 196)
        one, two, three = ('甲', '速度+5'), ('乙', '速度+30'), ('丙', '速度+1')
        sections = {id(top): [one, two], id(middle): [two, ('丙', '')], id(end): [three]}
        current = top

        def swipe(point, delta):
            nonlocal current
            # A coarse swipe jumps past the second heading, as on the calibrated dialog.
            current = middle if current is top and abs(delta) <= 100 else end

        window.scroll = swipe
        runner._wait = Mock()
        runner._take = lambda expected: (current, effects_page) if effects_page in expected else (snapshot, page)
        runner.vision.fields = Mock(return_value={'title': [Hit('测试事件', .99, (10, 10))]})
        runner.vision.text = Vision.text
        runner.vision.ocr = Mock()
        options = [Hit(name, .99, (10, idx * 40)) for idx, (name, _) in enumerate((one, two, three), 1)]
        runner.vision.ocr.scan.return_value = options
        runner.vision.named_target = lambda *args: next(h.point for h in options if h.text == args[-1][0])
        runner._click = Mock()
        runner._click_named = Mock()
        runner._available = Mock(return_value=True)
        runner._reject_unchanged = Mock()
        with patch('arc_assistant.runner.event_sections', side_effect=lambda image, *_: sections[id(image)]):
            runner._event(snapshot, page)
            self.assertEqual(runner._click_named.call_args.args[2], ('乙',))
            self.assertEqual(runner._click_named.call_args.kwargs['decision']['option_effects'],
                             ['速度+5', '速度+30', '速度+1'])
            # Never choose if the middle option still lacks a bounded read.
            current = top
            sections[id(middle)] = [('乙', ''), ('丙', '')]
            runner._click_named.reset_mock()
            with self.assertRaisesRegex(ReadError, '选项效果未完整显示 3 组结果'):
                runner._event(snapshot, page)
            runner._click_named.assert_not_called()

    def test_event_recovers_split_button_label_but_requires_all_rows_to_match(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.state = State(8, dict.fromkeys(STATS, 120), 100)
        page, effect_page = 'event', 'flow_event_effects_tall'
        image = window.capture()
        first, second = '先休息吧？', '有什么能帮你的吗？'
        box_1, box_2 = [.1, .2, .8, .3], [.1, .4, .8, .5]
        full_text = {(0, .2, 1, .3): first, (0, .4, 1, .5): second}
        runner.vision.pages[page] = {'regions': {'options': [0, 0, 1, 1]}, 'targets': {
            'choice_2': {'box': box_2}, 'choice_1': {'box': box_1}, 'effects': {}}}
        runner.vision.pages[effect_page] = {'regions': {'effects': [0, 0, 1, 1]}}
        runner.vision.fields = Mock(return_value={'title': [Hit('测试事件', .99, (0, 0))]})
        runner.vision.text = Vision.text
        runner.vision.target = lambda _, __, key: (15, 60 if key == 'choice_1' else 100)
        runner.vision.named_target = Mock(side_effect=ReadError('扫描把一行分成了两段'))
        runner.vision.ocr = Mock()
        runner.vision.ocr.line.side_effect = lambda _, box: [Hit(full_text[tuple(box)], .99, (0, 0))]
        runner._take = lambda names: (image, next(iter(names)) if len(names) == 1 else effect_page)
        runner._click = Mock()
        runner._click_named = Mock()
        runner._reject_unchanged = Mock()
        with patch('arc_assistant.runner.event_sections', return_value=[(first, '体力+15'), (second, '力量+15')]):
            runner._event(image, page)
            self.assertEqual(runner._click.call_args.args[2], 'choice_2')
            self.assertEqual(runner._click.call_args.kwargs['decision']['chosen_option'], 2)
            runner._click_named.assert_not_called()
            runner._click.reset_mock()
            # Even if the better button matches, the other must also be verified.
            runner.vision.ocr.line.side_effect = lambda _, box: [Hit(second, .99, (0, 0))]
            with self.assertRaisesRegex(ReadError, '无法在已标定的事件按钮核对'):
                runner._event(image, page)
            self.assertEqual([c.args[2] for c in runner._click.call_args_list], ['effects', 'next'])

    def test_text_anchor_requires_unique_exact_high_confidence_text_and_template(self):
        image = Image.new('RGB', (120, 200), 'white')
        crop = [.05, .05, .2, .15]
        layout = {'pages': {'result': {'anchors': [template_for(image, crop)], 'text_anchors': [
            {'box': [.45, .8, .55, .9], 'labels': ['点击']}]}}}
        ocr = Mock()
        hit = Hit('点击', .99, (60, 165))
        ocr.scan.return_value = [hit]
        vision = Vision(layout, ocr)
        self.assertEqual(vision.identify(image), 'result')
        for results in ([Hit('点击', .7, (60, 165))], [Hit('点击参赛', .99, (60, 165))], [hit, hit]):
            ocr.scan.return_value = results
            with self.assertRaises(ReadError):
                vision.identify(image)

    def test_line_target_clicks_only_exact_high_confidence_text(self):
        image = Image.new('RGB', (120, 200), 'white')
        box = [.4, .8, .6, .9]
        spec = {'box': box, 'labels': ['点击'], 'mode': 'line'}
        ocr = Mock()
        vision = Vision({'pages': {'rank': {'targets': {'next': spec}}}}, ocr)
        ocr.line.return_value = [Hit('点击', .99, (60, 171))]
        self.assertEqual(vision.target(image, 'rank', 'next'), (60, 170))
        for text, score in [('点击', .7), ('点击参赛', .99)]:
            ocr.line.return_value = [Hit(text, score, (60, 170))]
            with self.assertRaisesRegex(ReadError, '预期按钮文字'):
                vision.target(image, 'rank', 'next')
        ocr.scan.assert_not_called()

    def test_evolution_rows_use_header_offsets_and_radio_colors(self):
        image = Image.new('RGB', (649, 1153), 'white')
        draw = ImageDraw.Draw(image)
        for y in (108, 605):
            draw.rectangle((28, y, 610, y + 21), fill=(117, 201, 12))
        draw.rectangle((49, 412, 69, 430), fill=(140, 210, 36))
        draw.rectangle((49, 909, 69, 926), fill=(219, 219, 223))

        def scan(frame, box):
            y = (box[1] + box[3]) / 2
            label = min(((.14, '原技能甲'), (.32, '进化甲'), (.57, '原技能乙'), (.75, '进化乙')),
                        key=lambda item: abs(y - item[0]))[1]
            return [Hit(label, .99, (200, round(y * 1153)))]

        vision = Vision({}, Mock(scan=scan))
        rows = read_evolution_rows(image, vision, EVOLUTION_SELECT)
        self.assertEqual(evolution_pairs(rows), [('原技能甲', '进化甲'), ('原技能乙', '进化乙')])
        self.assertEqual([row.selected for row in rows], [True, False])
        draw.rectangle((623, 130, 629, 370), fill=(125, 120, 142))
        with self.assertRaisesRegex(ReadError, '进化确认列表未完整显示'):
            read_evolution_rows(image, vision, EVOLUTION_CONFIRM)
