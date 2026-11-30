import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from arc_assistant.data import STATS
from arc_assistant.events import effect_signature
from arc_assistant.evolutions import (EVOLUTION_CONFIRM, EVOLUTION_SELECT, EvolutionRow,
                                      evolution_pairs, read_evolution_rows)
from arc_assistant.planner import State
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
        with patch('arc_assistant.runner.read_evolution_rows', side_effect=[start, first, selected, confirmed]), patch(
                'arc_assistant.runner.enabled_evolution_submit', return_value=(40, 200)):
            runner._evolve_skills(window.capture(), EVOLUTION_SELECT)
            runner._evolve_skills(window.capture(), EVOLUTION_CONFIRM)
        self.assertEqual(window.actions, [(25, 60), (25, 160), (40, 200)])
        self.assertEqual(runner._click.call_args.kwargs['decision']['choices'], ['进化甲', '进化乙'])
        self.assertIsNone(runner._evolution_pending)
        with patch('arc_assistant.runner.read_evolution_rows', return_value=[replace(start[0], name='其他进化')]):
            with self.assertRaisesRegex(ReadError, '不在本局已学技能和方案规则中'):
                runner._evolve_skills(window.capture(), EVOLUTION_SELECT)
        self.assertEqual(len(window.actions), 3)

    def test_rank_popup_requires_a_race_context(self):
        runner, window, _ = test_core.RunnerTest().runner()
        with self.assertRaisesRegex(ReadError, '没有对应的局内赛事'):
            runner._simple_page(window.capture(), 'flow_race_rank_other')
        self.assertFalse(window.actions)

    def test_event_scroll_match_preserves_effect_signs(self):
        self.assertNotEqual(effect_signature('体力+10'), effect_signature('体力−10'))
        self.assertEqual(effect_signature('体力 ＋１０'), effect_signature('体力+10'))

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
