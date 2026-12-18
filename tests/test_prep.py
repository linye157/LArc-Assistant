from dataclasses import replace
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import Mock

from PIL import Image

from arc_assistant.data import DATA, STYLE
from arc_assistant.prep import NEXT, POINTS, SIZE, _quote, prepare
from arc_assistant.recipes import load_recipe, shortlist
from arc_assistant.trace import summarize
from arc_assistant.vision import Hit, ReadError
import test_core

EXAMPLE = DATA / 'prep-recipes' / 'preset.example.json'


class RecipeTest(unittest.TestCase):
    def setUp(self):
        self.recipe = load_recipe(EXAMPLE)

    def test_explicit_deck_and_profile_binding(self):
        r = self.recipe
        r.verify_career(r.career)
        for actual in (replace(r.career, costume='其他'), replace(r.career, style='pace'),
                       replace(r.career, deck=(*r.deck[:-1], {**r.deck[-1], 'level': 45})),
                       replace(r.career, deck=(*r.deck[:-1], {**r.deck[-1], 'type': 'power'})),
                       replace(r.career, deck=tuple(reversed(r.deck)))):
            with self.assertRaises(ReadError):
                r.verify_career(actual)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'example.local.json'
            raw = json.loads(EXAMPLE.read_text(encoding='utf-8'))
            raw['profile'] = str(r.profile_path.resolve())
            for change in ({'profile_identity': 'wrong'}, {'deck': [raw['deck'][0]] * 6},
                           {'parents': [raw['parents'][0]] * 2}, {'max_rental_coins': -1}):
                path.write_text(json.dumps({**raw, **change}), encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_recipe(path)

    def test_shortlist_requires_verified_nine_blue_and_preserves_red_unique_gates(self):
        r = self.recipe
        row = r.parents[1]
        legacy = {k: v for k, v in row.items() if k != 'blue_lineage'}
        blue = lambda *stars: [{'stat': 'power', 'stars': n} for n in stars]
        rows = [legacy, {**legacy, 'lineage_blue_stars': 9},
                {**row, 'blue_lineage': blue(3, 2, 3)},
                {**row, 'blue_lineage': blue(2, 3, 3)},  # inconsistent with the direct slot
                {**row, 'blue_stars': 2, 'blue_lineage': blue(2, 3, 3)},
                {**row, 'red_stars': 2, 'lineage_red_stars': 8},
                {**row, 'unique_stars': 2}, {**row, 'lineage_red_stars': 7},
                {**row, 'costume': '另一套'}, row]
        self.assertEqual(shortlist(r, rows), [10])
        card = r.support_search
        self.assertEqual(shortlist(r, [{**card, 'level': 45}, card, {**card, 'title': '其他'}], support=True), [2])

    def test_power_first_then_relevant_white_skill_coverage_and_stars(self):
        r = replace(self.recipe, parent_search={**self.recipe.parent_search,
                                                'preferred_blue': ['power']})
        base = r.parents[1]
        def candidate(blues, whites, rating=21000):
            return {**base, 'blue': blues[0], 'rating': rating,
                    'blue_lineage': [{'stat': k, 'stars': 3} for k in blues],
                    'white_skill_factors': [{'name': name, 'stars': n} for name, n in whites]}
        a, b = r.parent_search['wanted_white_skills']
        rows = [candidate(('power', 'power', 'power'), [(a, 3), (a, 1), ('无关白技', 3)], 30000),
                candidate(('stamina', 'power', 'power'), [(a, 3), (b, 3)]),
                candidate(('power', 'power', 'power'), [(a, 2), (b, 1)]),
                candidate(('power', 'power', 'power'), [(a, 3), (b, 2)]),
                candidate(('power', 'power', 'power'), [(a, 3)]),
                candidate(('power', 'power', 'stamina'), [(a, 3), (b, 3)])]
        self.assertEqual(shortlist(r, rows), [4, 3, 1, 5, 2, 6])

    def test_owned_slot_preserves_own_red_unique_and_uses_same_blue_gate(self):
        r = self.recipe
        own = r.parents[0]
        unverified = {k: v for k, v in own.items() if k != 'blue_lineage'}
        weaker = {**own, 'blue_lineage': [*own['blue_lineage'][:2], {'stat': 'power', 'stars': 2}]}
        rows = [r.parents[1], unverified, own, {**own, 'source': 'borrow'}, weaker]
        self.assertEqual(shortlist(r, rows, parent_slot=0), [3])
        with self.assertRaisesRegex(ReadError, '自有亲本祖辈蓝因子不是各 3 星'):
            replace(r, parents=(weaker, r.parents[1])).verify_parent_lineages()
        filters = r.search_filters(parent_slot=0)['parent']
        self.assertEqual(filters['source'], 'own')
        self.assertEqual(filters['unique'], own['unique'])
        self.assertEqual(filters['required_blue_stars_by_slot'], [3, 3, 3])
        self.assertEqual(filters['min_lineage_blue_stars'], 9)

    def test_legacy_recipe_can_load_but_cannot_prepare_new_career(self):
        raw = json.loads(EXAMPLE.read_text(encoding='utf-8'))
        raw['profile'] = str(self.recipe.profile_path.resolve())
        for parent in raw['parents']:
            parent.pop('blue_lineage')
        raw['parents'][0]['blue_stars'] = 1
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'legacy.json'
            path.write_text(json.dumps(raw), encoding='utf-8')
            r = load_recipe(path)
            r.verify_career(r.career)
            w = Mock()
            with self.assertRaisesRegex(ReadError, r'自有亲本本体蓝仅 1 星.*租借亲本未逐格核实'):
                prepare(w, Mock(), r, advance=True)
            w.capture.assert_not_called()
            w.click.assert_not_called()


class PrepWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.recipe = load_recipe(EXAMPLE)
        self.ocr = Mock()
        self.ocr.scan.return_value = [Hit(name, .99, (322, 350)) for name in (
            self.recipe.profile.character, self.recipe.profile.costume, STYLE[self.recipe.profile.style],
            '是否消耗金币、训练值开始养成？')]
        self.ocr.line.side_effect = lambda _frame, area: [Hit(
            '100' if area[0] > .45 and area[0] < .57 else '70' if area[1] > .83 else '14,650', .99, (1, 1))]

    def test_quote_checks_plain_tp_and_fee_cap(self):
        img = Image.new('RGB', SIZE)
        self.assertEqual(_quote(img, self.ocr, self.recipe)['rental_coins'], 14650)
        with self.assertRaisesRegex(ReadError, '费用'):
            _quote(img, self.ocr, replace(self.recipe, max_rental_coins=10000))
        self.ocr.line.side_effect = [[Hit('100', .99, (1, 1))], [Hit('40', .99, (1, 1))]]
        with self.assertRaisesRegex(ReadError, '30 TP'):
            _quote(img, self.ocr, self.recipe)

    def test_discount_requires_matching_explicit_price(self):
        self.ocr.line.side_effect = lambda _frame, area: [Hit(
            '90' if .45 < area[0] < .57 else '75' if area[1] > .83 else '7,330', .99, (1, 1))]
        img = Image.new('RGB', SIZE)
        with self.assertRaisesRegex(ReadError, '30 TP'):
            _quote(img, self.ocr, self.recipe)
        self.assertEqual(_quote(img, self.ocr, self.recipe, price=15),
                         {'tp_before': 90, 'tp_after': 75, 'rental_coins': 7330})

    def test_quote_rechecks_unreadable_zero_without_inventing_a_balance(self):
        image = Image.new('RGB', SIZE)
        self.ocr.line.side_effect = [[Hit('30', .99, (1, 1))], [Hit('。', .9, (1, 1))],
                                     [Hit('14,650', .99, (1, 1))]]
        words = self.ocr.scan.return_value
        self.ocr.scan.side_effect = [words, [Hit('0', .99, (1, 1))], words]
        self.assertEqual(_quote(image, self.ocr, self.recipe),
                         {'tp_before': 30, 'tp_after': 0, 'rental_coins': 14650})
        self.ocr.line.side_effect = [[Hit('30', .99, (1, 1))], [Hit('。', .9, (1, 1))]]
        self.ocr.scan.side_effect = [words, []]
        with self.assertRaisesRegex(ReadError, '30 TP'):
            _quote(image, self.ocr, self.recipe)

    def test_visible_preset_is_reused_and_quote_is_never_clicked(self):
        phases = ['lobby', 'scenario', 'trainee', 'parents', 'deck', 'borrow', 'ready', 'quote']
        images = [Image.new('RGB', SIZE) for _ in phases]
        phase_of = dict(zip(map(id, images), phases))
        window, ui = Mock(), Mock()
        window.capture.side_effect = images
        window.stop_requested.return_value = False
        ui.phase.side_effect = lambda im, allowed: phase_of[id(im)] if phase_of[id(im)] in allowed else None
        ui.find_loan.return_value = (78, 400)
        result = prepare(window, ui, self.recipe, advance=True, ocr=self.ocr, report=lambda _: None)
        self.assertEqual(result['tp_after'], 70)
        self.assertEqual([call.args[0] for call in window.click.call_args_list],
                         [POINTS[p] if p in POINTS else (78, 400) for p in phases[:-1]])
        self.assertNotIn('quote', NEXT)

    def test_unrelated_or_changed_screen_never_clicks_again(self):
        window, ui = Mock(), Mock()
        window.capture.return_value = Image.new('RGB', SIZE)
        window.stop_requested.return_value = False
        ui.phase.side_effect = ['lobby', None]
        with self.assertRaises(ReadError):
            prepare(window, ui, self.recipe, advance=True, clock=iter([0, 0, 15]).__next__, report=lambda _: None)
        window.click.assert_called_once_with(POINTS['lobby'])
        window.click.reset_mock()
        ui.phase.side_effect = None
        ui.phase.return_value = None
        with self.assertRaises(ReadError):
            prepare(window, ui, self.recipe, advance=False, clock=iter([0, 15]).__next__)
        window.click.assert_not_called()


class SupervisingTest(unittest.TestCase):
    def test_transition_wait_accepts_late_home_without_replaying(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.transition_wait = 150
        runner._take = Mock(return_value=(window.capture(), 'home'))
        runner.report = Mock()
        self.assertEqual(runner._await_transition(phase='turn_action', timeout=32, after_turn=24)[1], 'home')
        runner._take.assert_called_once_with(None, timeout=150, skip=(), after_turn=24)
        runner.report.assert_called_once()
        self.assertFalse(window.actions)

    def test_race_entry_waits_for_late_details_without_resubmitting(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.transition_wait = 150
        runner._race_open = {'turn': 65, 'aliases': ['福伊锦标'], 'name': '福伊锦标'}
        runner._race_selected = True
        runner.vision.pages['race'] = {'fields': {'selected_name': (0, 0, 1, 1)}}
        runner.vision.fields = Mock(return_value={'selected_name': []})
        runner.vision.text = Mock(return_value='福伊锦标')
        image = window.capture()
        runner._take = Mock(side_effect=[(image, 'race'), (image, 'flow_represent_confirm')])
        runner._click = Mock()
        runner._race(image, 'race')
        runner._click.assert_called_once_with(image, 'race', 'enter',
                                              decision={'kind': 'race_entry', 'race': '福伊锦标'})
        self.assertEqual(runner._next_observation[1], 'flow_represent_confirm')
        self.assertEqual(runner._take.call_args.kwargs,
                         {'timeout': 150, 'skip': ('race',), 'after_turn': None})

    def test_verified_race_schedule_clicks_once_even_if_it_does_not_advance(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.transition_wait = 150
        page = 'flow_represent_schedule'
        runner.vision.layout.setdefault('flow', {})[page] = [{'target': 'next', 'repeat': True}]
        runner._available = Mock(return_value=True)
        runner._click = Mock()
        runner._take = Mock(side_effect=ReadError('超时'))
        with self.assertRaisesRegex(ReadError, '超时'):
            runner._simple_page(window.capture(), page)
        runner._click.assert_called_once()
        runner._take.assert_called_once_with(None, timeout=150, skip=(page,), after_turn=None)


class ClosingAndHomeTests(unittest.TestCase):
    def test_exact_home_frame_reuses_ocr_but_new_frame_or_baseline_does_not(self):
        runner, window, _ = test_core.RunnerTest().runner()
        real = runner.vision.home
        runner.vision.home = Mock(side_effect=real)
        im, page = runner._take({'home'})
        runner._observe_home(im, page)
        runner._read_stats(im, page)
        self.assertEqual(runner.vision.home.call_count, 1)
        runner._observe_home(im, page)
        runner._observe_home(window.capture(), page)
        self.assertEqual(runner.vision.home.call_count, 3)

    def test_closing_allowlist_stops_early_and_reserves_budget_for_first_target(self):
        runner, window, messages = test_core.RunnerTest().runner()
        runner.core_skills = ('核心', '继承')
        runner.vision.visible_skills = Mock(side_effect=[ [('继承', 120, (1, 1))], [('核心', 160, (1, 1))] ])
        frames = [window.capture() for _ in range(3)]
        runner._skill_frames = Mock(side_effect=[iter(frames[:1]), iter(frames)])
        runner._continue_skill_draft = Mock()
        runner._available = Mock(return_value=False)
        runner._buy_visible_skills(frames[0], 'skills', 220, {'可选': {'name': '可选'}})
        self.assertEqual(runner.vision.visible_skills.call_count, 2)
        self.assertTrue(all(set(call.args[2]) == {'核心', '继承'}
                            for call in runner.vision.visible_skills.call_args_list))
        self.assertEqual(runner._skill_draft['choices'], [{'name': '核心', 'cost': 160}])
        self.assertEqual(messages[-1][1]['unavailable'], [])

    def test_explicit_base_is_reserved_only_when_upgrade_is_not_selected(self):
        gold, base, unique = '金技', '白技', '继承'
        catalog = {gold: {'name': gold, 'replaces': base}, base: {'name': base}}
        for gold_offer, points, learned, expected in (
            (True, 500, set(), [gold, unique]),
            (False, 500, set(), [unique, base]),
            (True, 200, set(), [unique, base]),
            (False, 500, {gold}, [unique]),
            (True, 500, {base}, [gold, unique]),
        ):
            with self.subTest(gold_offer=gold_offer, points=points, learned=learned):
                runner, window, messages = test_core.RunnerTest().runner()
                runner.core_skills = (gold, unique, base)
                runner._learned_skills = learned
                offers = {base: 70, unique: 120, **({gold: 330} if gold_offer else {})}
                runner.vision.visible_skills = Mock(side_effect=lambda im, page, names: [
                    (name, cost, (1, 1)) for name, cost in offers.items() if name in names])
                runner._skill_frames = Mock(side_effect=lambda im, page, direction: iter((im,)))
                runner._continue_skill_draft = Mock()
                runner._available = Mock(return_value=False)
                runner._buy_visible_skills(window.capture(), 'skills', points, catalog)
                self.assertEqual([x['name'] for x in runner._skill_draft['choices']], expected)

    def test_extras_use_only_surplus_and_never_duplicate_core_family(self):
        for missing, expected in ((False, {'核心', '额外'}), (True, set())):
            with self.subTest(missing=missing):
                runner, window, messages = test_core.RunnerTest().runner()
                runner.core_skills = ('核心',)
                runner.extra_skills = ('白技', '额外', '未知')
                runner.state = runner.vision.home(window.capture(), 'home')
                catalog = {'核心': {'name': '核心', 'kind': 'mid_speed', 'replaces': '白技'},
                           '白技': {'name': '白技', 'kind': 'mid_speed'},
                           '额外': {'name': '额外', 'kind': 'mid_speed'}}
                offers = {'白技': 70, '额外': 150, **({} if missing else {'核心': 200})}
                runner.vision.visible_skills = Mock(side_effect=lambda im, page, names: [
                    (name, cost, (1, 1)) for name, cost in offers.items() if name in names])
                runner._skill_frames = Mock(side_effect=lambda im, page, direction: iter((im,)))
                runner._continue_skill_draft = Mock()
                runner._leave_skills = Mock()
                runner._available = Mock(return_value=False)
                runner._buy_visible_skills(window.capture(), 'skills', 500, catalog)
                choices = runner._skill_draft['choices'] if runner._skill_draft else []
                self.assertEqual({x['name'] for x in choices}, expected)

    def test_unlocated_optional_is_dropped_but_core_confirmation_still_used(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner.core_skills, runner.extra_skills = ('核心',), ('额外',)
        runner._skill_draft = {'choices': [{'name': '核心', 'cost': 200}, {'name': '额外', 'cost': 100}],
                               'points_before': 500, 'remaining': 300, 'picked': ['核心']}
        image = window.capture()
        runner.vision.visible_skills = Mock(return_value=[])
        runner._skill_frames = Mock(side_effect=lambda im, page, direction: iter((im,)))
        runner._click = Mock()
        runner._continue_skill_draft(image, 'skills', {})
        self.assertEqual(runner._skill_batch['choices'], [{'name': '核心', 'cost': 200}])
        self.assertEqual(runner._skill_batch['remaining'], 300)
        runner._click.assert_called_once_with(image, 'skills', 'confirm')

    def test_unavailable_core_does_not_fall_back_to_filler(self):
        runner, window, messages = test_core.RunnerTest().runner()
        runner.core_skills = ('核心',)
        runner.state = runner.vision.home(window.capture(), 'home')
        runner._available = Mock(return_value=False)
        runner._skill_frames = Mock(side_effect=lambda im, page, direction: iter((im,)))
        runner.vision.visible_skills = Mock(return_value=[])
        runner._leave_skills = Mock()
        runner._buy_visible_skills(window.capture(), 'skills', 500, {'可选': {'name': '可选'}})
        self.assertEqual(messages[-1][1]['unavailable'], ['核心'])
        self.assertIsNone(runner._skill_draft)
        runner._leave_skills.assert_called_once()


class LiveContinuityTests(unittest.TestCase):
    def test_long_valid_career_does_not_stop_at_old_global_transition_cap(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner._simple_page = Mock()
        runner._home = Mock()
        runner.vision.fields = Mock(return_value={})
        def frames():
            for turn in range(1, 31):
                window.turn = turn
                yield window.capture(), 'home'
                for line in range(18):
                    yield Image.new('RGB', (40, 60), (line, turn, 0)), 'flow_dialog_green'
            yield window.capture(), 'done'
        runner._take = Mock(side_effect=frames())
        runner.run()
        self.assertEqual(runner._simple_page.call_count, 540)
        self.assertEqual(runner._home.call_count, 30)

    def test_same_turn_retains_a_bounded_page_budget(self):
        runner, window, _ = test_core.RunnerTest().runner()
        runner._home = Mock()
        runner._simple_page = Mock()
        runner._take = Mock(side_effect=iter([(window.capture(), 'home')] + [
            (Image.new('RGB', (40, 60), (n, 0, 0)), 'flow_dialog_green') for n in range(98)]))
        with self.assertRaisesRegex(ReadError, '同一回合页面操作达到上限'):
            runner.run()
        self.assertEqual(runner._simple_page.call_count, 95)

    def test_skip_classifier_distinguishes_the_second_arrow_from_alignment_noise(self):
        from PIL import ImageDraw
        from arc_assistant.presentation import _reference, skip_mode

        for mode in ('off', 'single', 'double'):
            with self.subTest(mode=mode):
                im = Image.new('RGB', (649, 1153))
                im.paste(_reference(mode), (177, 1110))
                ImageDraw.Draw(im).line((177, 1110, 177, 1136), fill='white', width=1)
                self.assertEqual(skip_mode(im), mode)

    def test_skip_toggle_reads_each_distinct_next_mode(self):
        from arc_assistant.presentation import _reference, verify_fast_presentation

        runner, window, _ = test_core.RunnerTest().runner()
        def frame(mode):
            im = Image.new('RGB', (649, 1153))
            if mode:
                im.paste(_reference(mode), (177, 1110))
            return im, 'home'
        runner._wait = Mock()
        window.click = Mock()
        runner._take = Mock(side_effect=[frame('off'), frame('single'), frame('double')])
        verify_fast_presentation(runner, frame('off'))
        self.assertEqual(window.click.call_count, 2)
        window.click.reset_mock()
        runner._take = Mock(return_value=frame('single'))
        with self.assertRaisesRegex(ReadError, '未重按'):
            verify_fast_presentation(runner, frame('single'))
        window.click.assert_called_once()
        window.click.reset_mock()
        with self.assertRaisesRegex(ReadError, '未点击'):
            verify_fast_presentation(runner, frame(None))
        window.click.assert_not_called()


class TraceTest(unittest.TestCase):
    def test_aggregates_without_revealing_decisions(self):
        def row(t, tag, minute, second, **data):
            return {"type": tag, "observed_turn": t, "time": f"2026-01-01T00:{minute:02}:{second:02}+08:00", "data": data}
        result = summarize([
            row(24, 'state', 0, 0), row(24, 'candidates', 0, 13),
            row(24, 'decision', 0, 14, kind='turn_action', secret='private name'),
            row(24, 'transition', 1, 12, phase='turn_action', seconds=58),
            row(24, 'status', 1, 13, status='paused', reason='未识别界面 private name'),
            row(25, 'state', 1, 14), row(25, 'state', 1, 15),
        ])
        self.assertEqual(result['scan_le_60s']['median_seconds'], 13)
        self.assertEqual(result['commit_to_home_le_180s']['median_seconds'], 60)
        self.assertEqual(result['pause_counts'], {'transition': 1})
        self.assertNotIn('private name', str(result))
