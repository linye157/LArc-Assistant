"""Validate reusable pre-career recipes and compare rental candidates offline."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .career import Career
from .data import STATS, normalized, read_json
from .profiles import RunProfile, load_profile
from .session import deck_signature
from .vision import ReadError

CARD_TYPES = {*STATS, 'friend', 'group'}
RED = {'草地', '泥地', '短距离', '英里', '中距离', '长距离', '领跑', '跟前', '居中', '后追'}
APTITUDES = {'surface', 'distance', 'style'}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _int(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def _parent(row):
    if not isinstance(row, dict) or not all(_text(row.get(k)) for k in ('name', 'costume', 'unique')):
        raise ValueError('亲本须注明角色、服装和直亲固有')
    if (row.get('blue') not in STATS or not isinstance(row.get('red'), str) or row['red'] not in RED
            or any(not _int(row.get(k), 1, 3) for k in ('blue_stars', 'red_stars', 'unique_stars'))
            or not _int(row.get('lineage_red_stars'), row['red_stars'], row['red_stars'] + 6)):
        raise ValueError('亲本因子须含蓝/红/固有的本体星数，以及同一红因子的三代总星数')
    if not _int(row.get('rating'), 1, 99999):
        raise ValueError('须记录亲本评分用于重定位，评分不用于排序')
    if 'blue_lineage' in row:
        lineage = row['blue_lineage']
        if (not isinstance(lineage, list) or len(lineage) != 3
                or any(not isinstance(factor, dict) or set(factor) != {'stat', 'stars'}
                       or factor['stat'] not in STATS or not _int(factor['stars'], 1, 3)
                       for factor in lineage)):
            raise ValueError('blue_lineage 须逐格填写本体及两位祖辈的蓝因子属性和星数')
        if lineage[0] != {'stat': row['blue'], 'stars': row['blue_stars']}:
            raise ValueError('blue_lineage 第一格须与本体蓝因子一致')
    if 'white_skill_factors' in row and (
            not isinstance(row['white_skill_factors'], list)
            or any(not isinstance(factor, dict) or set(factor) != {'name', 'stars'}
                   or not _text(factor['name']) or not normalized(factor['name'])
                   or not _int(factor['stars'], 1, 3) for factor in row['white_skill_factors'])):
        raise ValueError('white_skill_factors 须填写已核实的白色技能因子名称和星数')
    return row


def _has_nine_blue(parent):
    lineage = parent.get('blue_lineage', ())
    return (parent['blue_stars'] == 3 and len(lineage) == 3
            and all(factor['stars'] == 3 for factor in lineage))


@dataclass(frozen=True)
class PrepRecipe:
    profile: RunProfile
    profile_path: Path
    parents: tuple
    deck: tuple
    parent_search: dict
    aptitude: dict
    compatibility: str
    max_rental_coins: int
    references: Path | None

    @property
    def career(self):
        p = self.profile
        return Career(p.scenario, p.character, p.costume, self.deck, p.style)

    def verify_career(self, career):
        if (career.style != self.profile.style or deck_signature(self.career) != deck_signature(career)
                or any(want['type'] != have['type'] for want, have in zip(self.deck, career.deck))):
            raise ReadError('当前角色、跑法或六卡与开局配方不符，未提交局内行动')

    @property
    def support_search(self):
        return next(c for c in self.deck if c['source'] == 'borrow')

    def parent_requirements(self, slot=1):
        if slot == 1:
            return self.parent_search
        # For an owned replacement verify the same identity/red/unique commitments.
        own = self.parents[0]
        return {**self.parent_search, 'red': own['red'], 'unique': own['unique'],
                'min_red_stars': own['red_stars'], 'min_lineage_red_stars': own['lineage_red_stars'],
                'min_unique_stars': own['unique_stars']}

    def verify_parent_lineages(self):
        """Fail closed for new starts; legacy recipes remain readable for scouting/resume."""
        issues = []
        for label, parent in zip(('自有亲本', '租借亲本'), self.parents):
            if parent['blue_stars'] != 3:
                issues.append(f"{label}本体蓝仅 {parent['blue_stars']} 星")
            elif 'blue_lineage' not in parent:
                issues.append(f'{label}未逐格核实三代蓝因子')
            elif not _has_nine_blue(parent):
                issues.append(f'{label}祖辈蓝因子不是各 3 星')
        if issues:
            raise ReadError('开局须双亲各为 3+3+3 蓝：' + '；'.join(issues) + '。未推进开局。')

    def search_filters(self, *, parent_slot=1):
        """Search terms for the browser/game UI, never a list of trainer IDs."""
        target = self.parents[parent_slot]
        return {'parent': {**self.parent_requirements(parent_slot),
                           'name': target['name'], 'costume': target['costume'],
                           'source': target['source'], 'required_blue_stars_by_slot': [3, 3, 3],
                           'min_lineage_blue_stars': 9},
                'support': dict(self.support_search)}


def load_recipe(path):
    path = Path(path)
    raw = read_json(path)
    if not isinstance(raw, dict) or type(raw.get('schema_version')) is not int or raw['schema_version'] != 1:
        raise ValueError('开局配方 schema_version 必须为 1')
    profile_path = path.parent / raw['profile']
    profile = load_profile(profile_path)
    if profile.identity != raw.get('profile_identity') or profile.scenario != 'larc' or not profile.costume:
        raise ValueError('配方必须绑定精确的凯旋门方案版本和服装')
    parents = tuple(_parent(p) for p in raw['parents'])
    if len(parents) != 2 or {p.get('source') for p in parents} != {'own', 'borrow'}:
        raise ValueError('配方必须是自有和借用亲本各一位')
    if parents[0]['source'] != 'own':
        raise ValueError('请按编成次序填写：先自有亲本，再租借亲本')
    names = {normalized(p['name']) for p in parents}
    if len(names) != 2 or normalized(profile.character) in names:
        raise ValueError('直系亲本互不相同，且不能是育成角色')
    deck = tuple(raw['deck'])
    if len(deck) != 6 or any(not isinstance(c, dict) or not _text(c.get('name')) or not _text(c.get('title'))
                             or c.get('type') not in CARD_TYPES or c.get('source') not in {'own', 'borrow'}
                             or not _int(c.get('level'), 1, 50) for c in deck):
        raise ValueError('须按槽位填写六张有效协助卡（角色、标题、类型、等级和来源）')
    if (tuple(c['source'] for c in deck) != ('own',) * 5 + ('borrow',)
            or len({normalized(c['name']) for c in deck}) != 6
            or any(normalized(c['name']) == normalized(profile.character) for c in deck)):
        raise ValueError('前五张自有，第六张借用，不能重复角色或使用育成角色的卡')
    policy = raw['parent_search']
    if (not isinstance(policy, dict) or policy.get('red') not in RED or not _text(policy.get('unique'))
            or any(not _int(policy.get(k), 1, 3) for k in ('min_red_stars', 'min_unique_stars'))
            or not _int(policy.get('min_lineage_red_stars'), policy['min_red_stars'], 9)
            or not isinstance(policy.get('preferred_blue'), list) or not policy['preferred_blue']
            or any(k not in STATS for k in policy['preferred_blue'])):
        raise ValueError('须填写借亲硬门槛：直亲红、三代同红、直亲固有及优先蓝因子')
    if len(set(policy['preferred_blue'])) != len(policy['preferred_blue']):
        raise ValueError('preferred_blue 不得重复')
    wanted = policy.get('wanted_white_skills', [])
    if (not isinstance(wanted, list) or any(not _text(name) or not normalized(name) for name in wanted)
            or len({normalized(name) for name in wanted}) != len(wanted)):
        raise ValueError('wanted_white_skills 须为去重的目标白色技能名称列表')
    if not _matches_parent_gate(parents[1], parents[1], policy):
        raise ValueError('保存的借亲未达到红因子或固有门槛')
    aptitude = raw['opening_aptitude']
    if (not isinstance(aptitude, dict) or set(aptitude) != APTITUDES
            or any(v not in {'A', 'S'} for v in aptitude.values())):
        raise ValueError('须填写场地、距离、跑法开局适性（A 或 S）')
    if raw['compatibility'] not in {'◎', '○', '△'} or not _int(raw['max_rental_coins'], 0, 999999):
        raise ValueError('须填写已核实相性及租借费用上限')
    references = path.parent / raw['references'] if raw.get('references') else None
    return PrepRecipe(profile, profile_path, parents, deck, policy, aptitude,
                      raw['compatibility'], raw['max_rental_coins'], references)


def _matches_parent_gate(candidate, expected, policy):
    return (normalized(candidate['name']) == normalized(expected['name'])
            and normalized(candidate['costume']) == normalized(expected['costume'])
            and candidate['red'] == policy['red'] and candidate['red_stars'] >= policy['min_red_stars']
            and candidate['lineage_red_stars'] >= policy['min_lineage_red_stars']
            and normalized(candidate['unique']) == normalized(policy['unique'])
            and candidate['unique_stars'] >= policy['min_unique_stars'])


def parent_key(candidate, expected, policy):
    if not _has_nine_blue(candidate) or not _matches_parent_gate(candidate, expected, policy):
        return None
    lineage = candidate['blue_lineage']
    blues = tuple(sum(factor['stars'] for factor in lineage if factor['stat'] == stat)
                  for stat in policy['preferred_blue'])
    wanted = {normalized(name) for name in policy.get('wanted_white_skills', ())}
    relevant = {}
    for factor in candidate.get('white_skill_factors', ()):
        name = normalized(factor['name'])
        if name in wanted:
            relevant[name] = max(relevant.get(name, 0), factor['stars'])
    return (blues, len(relevant), sum(relevant.values()), 'white_skill_factors' in candidate,
            candidate['red_stars'], candidate['lineage_red_stars'], candidate['unique_stars'])


def shortlist(recipe, rows, *, support=False, parent_slot=1):
    """Order eligible listings; never infer that a listing is still rentable in game."""
    ranked = []
    if support:
        card = recipe.support_search
    else:
        expected = recipe.parents[parent_slot]
        policy = recipe.parent_requirements(parent_slot)
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        if support:
            if (any(normalized(row.get(k)) != normalized(card[k]) for k in ('name', 'title', 'type'))
                    or not _int(row.get('level'), card['level'], 50)):
                continue
            key = (row['level'],)
        else:
            if row.get('source', expected['source']) != expected['source']:
                continue
            try:
                candidate = _parent(row)
            except ValueError:
                continue  # An incomplete/malformed row is not evidence of eligibility.
            key = parent_key(candidate, expected, policy)
            if key is None:
                continue
        # The program reports row numbers, not trainer IDs. IDs stay in the user's local candidate file.
        ranked.append((key, index + 1))
    return [index for _, index in sorted(ranked, key=lambda item: item[0], reverse=True)]
