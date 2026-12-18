"""Replay a previously audited LArc preflight up to (never including) the TP button."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import time

from PIL import Image

from .android import AndroidWindow
from .data import STYLE, normalized, read_json
from .recipes import load_recipe, shortlist
from .vision import OCR, ReadError, locate_icon, sane_number, template_for, template_matches

SIZE = (649, 1153)
# Every allowed click is a navigation or temporary selection; the quote has no click target.
# Personal reference images are captured only after the operator first audits the real build.
CARD_PATCHES = tuple((x, y, x + 137, y + 100) for x, y in ((60, 285), (249, 285), (442, 285),
                                                          (62, 532), (248, 532)))
CARD_LEVELS = tuple((x, y, x + 78, y + 23) for x, y in ((133, 440), (324, 440), (516, 440),
                                                       (133, 686), (324, 686)))
CHECKS = {
    'lobby': ((424, 965, 556, 1015), (272, 1075, 380, 1136)),
    'scenario': ((157, 577, 471, 716), (250, 951, 394, 992)),
    'trainee': ((24, 141, 169, 174), (38, 352, 152, 395), (250, 951, 394, 992)),
    'parents': ((24, 141, 170, 174), (38, 624, 288, 770), (348, 626, 587, 790),
                (148, 486, 365, 561), (453, 134, 516, 172), (250, 951, 394, 992)),
    'deck': (*CARD_PATCHES, *CARD_LEVELS, (478, 553, 563, 638)),
    'borrow': ((213, 43, 439, 77), (566, 883, 610, 930)),
    'ready': (*CARD_PATCHES, *CARD_LEVELS, (446, 530, 594, 703), (270, 950, 402, 988)),
    'quote': ((237, 43, 416, 74), (52, 107, 236, 160), (62, 180, 276, 211), (32, 267, 270, 405),
              (462, 323, 509, 375), (49, 455, 599, 643), (33, 708, 615, 825), (43, 838, 94, 887)),
}
POINTS = {'lobby': (495, 991), 'scenario': (324, 971), 'trainee': (324, 971),
          'parents': (324, 971), 'deck': (516, 596), 'ready': (328, 970)}
NEXT = {'lobby': ('scenario',), 'scenario': ('trainee',), 'trainee': ('parents',),
        'parents': ('deck', 'ready'), 'deck': ('borrow',), 'borrow': ('ready',), 'ready': ('quote',)}


def box(px):
    return [v / SIZE[i % 2] for i, v in enumerate(px)]


@dataclass(frozen=True)
class PrepUI:
    templates: dict
    loan: dict
    trainee_option: dict | None = None

    @classmethod
    def load(cls, directory):
        directory = Path(directory)
        crops = {}
        for phase, rects in CHECKS.items():
            with Image.open(directory / f'{phase}.png') as source:
                im = source.convert('RGB').resize(SIZE, Image.Resampling.LANCZOS)
                crops[phase] = tuple(template_for(im, box(rect)) for rect in rects)
        with Image.open(directory / 'loan.png') as source:
            im = source.convert('RGB')
            if not (30 <= im.width <= 102 and 65 <= im.height <= 142):
                raise ValueError('loan.png 应为含 Lv 的单张借卡小裁图（649×1153 坐标尺度）')
            loan = template_for(im, [0, 0, 1, 1])
            loan['box'] = box((0, 0, im.width, im.height))
        option = None
        if (directory / 'trainee-option.png').is_file():
            with Image.open(directory / 'trainee-option.png') as source:
                if not (24 <= source.width <= 101 and 24 <= source.height <= 123):
                    raise ValueError('trainee-option.png 必须是单个角色头像的局部裁图')
                option = template_for(source, [0, 0, 1, 1])
                option['box'] = box((0, 0, source.width, source.height))
        return cls(crops, loan, option)

    def phase(self, image, permitted):
        matches = [name for name in permitted if all(template_matches(image, t, .045)
                                                    for t in self.templates[name])]
        if not matches and 'trainee' in permitted and self.trainee_option:
            # The fixed heading proves this is the role chooser, not another portrait grid.
            if template_matches(image, self.templates['trainee'][0], .035):
                return 'trainee-picker'
        return matches[0] if len(matches) == 1 else None

    def find_trainee(self, image):
        return locate_icon(image, box((20, 576, 621, 865)), self.trainee_option, threshold=.978)

    def find_loan(self, image):
        return locate_icon(image, box((21, 195, 134, 885)), self.loan, threshold=.976)


def _quote(image, ocr, recipe, *, price=30):
    def number(x1, y1, x2, y2, limit):
        area = box((x1, y1, x2, y2))
        value = sane_number(ocr.line(image, area), 0, limit)
        # A single blue zero can look like punctuation to line-only OCR.
        # Re-read the same bounded cell; do not derive the price or balance.
        return value if value is not None else sane_number(ocr.scan(image, area), 0, limit)
    names = [normalized(h.text) for h in ocr.scan(image, box((23, 273, 619, 397))) if h.confidence >= .76]
    expected = (recipe.profile.character, recipe.profile.costume, STYLE[recipe.profile.style])
    if any(normalized(name) not in names for name in expected):
        raise ReadError('最终确认未识别到配方角色、服装和跑法；未提交')
    tp_before = number(298, 976, 360, 1018, 999)
    tp_after = number(393, 976, 453, 1018, 999)
    if price not in (15, 30) or tp_before is None or tp_after is None or tp_before - tp_after != price:
        raise ReadError(f'未可靠确认普通养成扣 {price} TP；未提交')
    text = ''.join(h.text for h in ocr.scan(image, box((30, 891, 620, 975))))
    if '消耗金币' in text:
        coins = number(188, 937, 302, 973, 999999)
    elif f'消耗{price}训练值' in text.replace(' ', ''):
        coins = 0
    else:
        coins = None
    if coins is None or coins > recipe.max_rental_coins:
        raise ReadError('租借费用未读清或超过配方上限；未提交')
    return {'tp_before': tp_before, 'tp_after': tp_after, 'rental_coins': coins}


def prepare(window, ui, recipe, *, advance=False, ocr=None, wait=time.sleep, clock=time.monotonic, report=print,
            price=30):
    """Default is a final-quote audit only. No code path presses 开始养成 (final confirmation)."""
    recipe.verify_parent_lineages()
    ocr = ocr or OCR()
    permitted = tuple(CHECKS) if advance else ('quote',)
    def capture():
        if window.stop_requested():
            raise ReadError('已停止开局预检')
        frame = window.capture()
        if frame.size != SIZE:
            raise ReadError('预检截图分辨率与开局标定不符，未点击')
        return frame
    def await_phase(pages, forbidden=()):
        deadline = clock() + 12
        while True:
            frame = capture()
            if (phase := ui.phase(frame, pages)) and phase not in forbidden:
                return frame, phase
            if clock() >= deadline:
                raise ReadError('未核实预期页面（' + ' / '.join(pages) + '）；停在原处，不重复点击')
            wait(.35)
    frame, phase = await_phase(permitted)
    while phase != 'quote':
        report(f'已核实开局步骤：{phase}')
        if phase == 'trainee-picker':
            point = ui.find_trainee(frame)
            if not point:
                raise ReadError('角色未预选且未能唯一匹配头像；请手选确切服装，不试点其他角色')
        elif phase == 'borrow':
            point = ui.find_loan(frame)
            if point is None:
                if window.stop_requested():
                    raise ReadError('已停止开局预检')
                window.click((587, 907))  # 已匹配该页刷新图标；最多一次
                deadline = clock() + 10
                while point is None and clock() < deadline:
                    wait(.4)
                    frame = capture()
                    if ui.phase(frame, ('borrow',)):
                        point = ui.find_loan(frame)
                if point is None:
                    raise ReadError('未唯一定位同款同等级借卡，停在列表；不换卡、不重复刷新')
        else:
            point = POINTS[phase]
        if window.stop_requested():
            raise ReadError('已停止开局预检')
        window.click(point)
        if phase == 'trainee-picker':
            frame, phase = await_phase(('trainee',), forbidden=('trainee-picker',))
        else:
            frame, phase = await_phase(NEXT[phase])
    return _quote(frame, ocr, recipe, price=price)


def main():
    parser = argparse.ArgumentParser(description='读取备赛配方、筛借用候选或复用已核实开局；不会扣 TP 或关注')
    parser.add_argument('recipe', type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--check', action='store_true')
    group.add_argument('--filters', action='store_true', help='离线输出工具箱搜借亲/借卡条件，不读取或关注账号')
    group.add_argument('--rank-parents', type=Path)
    group.add_argument('--rank-supports', type=Path)
    group.add_argument('--audit-quote', action='store_true')
    group.add_argument('--audit-image', type=Path, help='离线核对最终确认截图')
    group.add_argument('--prepare', action='store_true')
    parser.add_argument('--parent-slot', choices=('own', 'borrow'), default='borrow',
                        help='--filters / --rank-parents 的亲本槽位，默认为借亲')
    parser.add_argument('--adb')
    parser.add_argument('--serial')
    args = parser.parse_args()
    try:
        recipe = load_recipe(args.recipe)
        slot = int(args.parent_slot == 'borrow')
        if args.check:
            recipe.verify_parent_lineages()
            print(f'配方已校验：{recipe.profile.identity}；双亲各 9 星蓝、6 张协助卡。')
            return 0
        if args.filters:
            print(json.dumps(recipe.search_filters(parent_slot=slot), ensure_ascii=False, indent=2))
            return 0
        if path := args.rank_parents or args.rank_supports:
            print('符合门槛的候选（文件中的 1 起始行序，仍需实机验证）：',
                  shortlist(recipe, read_json(path), support=args.rank_supports is not None, parent_slot=slot))
            return 0
        recipe.verify_parent_lineages()
        if not recipe.references:
            raise ValueError('请先用实机审核并保存本地开局参考画面')
        ui = PrepUI.load(recipe.references)
        if args.audit_image:
            with Image.open(args.audit_image) as source:
                frame = source.convert('RGB').resize(SIZE, Image.Resampling.LANCZOS)
            if not ui.phase(frame, ('quote',)):
                raise ReadError('截图与已审核配方的最终确认页不匹配')
            quote = _quote(frame, OCR(), recipe)
        else:
            quote = prepare(AndroidWindow(args.adb, args.serial, size=SIZE), ui, recipe, advance=args.prepare)
        print(f"最终确认已核实：TP {quote['tp_before']}→{quote['tp_after']}，租借 {quote['rental_coins']} 金币；未开局。")
        return 0
    except (ReadError, OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f'{exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
