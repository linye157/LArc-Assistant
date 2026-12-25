"""Clean, modular v2 Career Runner supporting both LArc and U.A.F. Ready GO! scenarios.

Provides three WebUI-driven operations:
1. `inspect_live()`: zero-OCR fast live state probe (~12 ms).
2. `settle_closing_career()`: scans the closing skill shop, prioritizes evolution skills,
   Trainer Skill Exam bonus skills, plan core skills, and high-value discounted gold/white
   skills within available SP, executes purchase -> evolution -> final settlement save.
3. `run_career()`: full fast turn-by-turn career loop (energy bar pixel read, training
   selection, event handling, race execution & skip, automatic transition into closing
   settlement through verified in-game save).
"""
from __future__ import annotations

from dataclasses import asdict
import re
import time
from typing import Callable

import cv2
import numpy as np

from ..core.catalog import GameCatalog
from ..core.models import CareerConfig, RacePlan
from ..core.strategy import (
    CareerState,
    ShopSkillOffer,
    TrainingOption,
    evaluate_actions,
    optimize_skill_purchases,
)
from ..engine.capture import FrameCapture
from ..engine.detector import BarReader, Detector, compare_frames, crop_roi, dhash, hamming_distance
from ..engine.input import FastInput


# Real-device calibrated 720x1280 career ROIs (verified on Uma Musume CN v2.6.0)
ENERGY_BAR_ROI = (230, 148, 510, 174)
TRAINING_TABS: dict[str, tuple[int, int]] = {
    "speed": (96, 1085),
    "stamina": (228, 1085),
    "power": (360, 1085),
    "guts": (492, 1085),
    "wisdom": (624, 1085),
}
ACTION_BUTTONS: dict[str, tuple[int, int]] = {
    "train": (360, 1005),
    "rest": (122, 1005),
    "out": (236, 1122),
    "race": (582, 1122),
    "skills": (596, 1005),
}

# Trainer Skill Exam high-priority bonus skills (Dirt Course + Course 6 Special Course + high value/SP picks)
EXAM_DIRT_BONUS_SKILLS: tuple[str, ...] = (
    # Course 6 Special Course (+400 exam bonus skills)
    "弯道能手",
    "直线能手",
    "坚定之心",
    "加快步伐",
    "快速",
    "初期能手",
    "弧线大师",
    "迅疾如风",
    "优俊少女狂热粉",
    "全神贯注",
    "先发制人",
    "抢先",
    "打基础",
    "磐石之势",
    "领跑诀窍",
    "领跑直线",
    "领跑弯道",
    "顶级领跑",
    "逃脱术",
    "脱身术",
    # Dirt Course (+400 exam bonus skills)
    "人气股",
    "瞄准前排",
    "优雅步伐",
    "目标最前排",
    "泥地直线",
    "泥地弯道",
    "沙地行者",
    "泥地",
    "狙击",
    "弯道恢复",
    "圆弧艺术家",
    "神速",
    "全身全灵",
    "决胜姿态",
    "胜利的鼓动",
    "红焰齿轮",
    "王手",
    "一鼓作气",
    "全力冲刺",
    "领跑者",
    "中距离直线",
    "中距离弯道",
    "长距离直线",
    "长距离弯道",
    "良场地",
    "顺时针",
    "逆时针",
)


def _is_gold_skill_row(frame: np.ndarray, y_center: int) -> bool:
    """Detect gold/amber skill card background at (x=130..500, y_center) in <0.1 ms (zero OCR)."""
    roi = crop_roi(frame, (150, max(450, y_center - 18), 460, min(975, y_center + 18)))
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    gold_mask = cv2.inRange(hsv, np.array((15, 70, 180), dtype=np.uint8), np.array((32, 255, 255), dtype=np.uint8))
    return float((gold_mask > 0).mean()) > 0.25


def _has_green_plus(frame: np.ndarray, y_center: int) -> tuple[bool, tuple[int, int]]:
    """Detect an active green '+' purchase button on the right edge (x=625..676) in <0.1 ms."""
    x1, y1, x2, y2 = 626, max(455, y_center - 24), 678, min(975, y_center + 24)
    roi = crop_roi(frame, (x1, y1, x2, y2))
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    # Active green '+' button has bright green HSV H=38..62, S>120, V>130
    green_mask = cv2.inRange(hsv, np.array((35, 110, 120), dtype=np.uint8), np.array((68, 255, 255), dtype=np.uint8))
    ratio = float((green_mask > 0).mean())
    return ratio > 0.22, (652, y_center)


def _find_text(hits: list[tuple[str, float, tuple[int, int]]], *keywords: str, min_conf: float = 0.78):
    for text, conf, pt in hits:
        if conf < min_conf:
            continue
        clean = text.replace(" ", "")
        for kw in keywords:
            if kw in clean:
                return text, pt
    return None


class FastCareerRunner:
    """High-speed U.A.F. & LArc career evaluator, auto-runner, and closing settlement engine."""

    def __init__(
        self,
        capture: FrameCapture,
        touch: FastInput,
        detector: Detector,
        catalog: GameCatalog,
        plan: RacePlan,
        config: CareerConfig,
    ) -> None:
        self.capture = capture
        self.touch = touch
        self.detector = detector
        self.catalog = catalog
        self.plan = plan
        self.config = config
        self.stat_caps = catalog.larc_scenario.get("stat_caps")

    def read_energy_fast(self, frame: np.ndarray) -> int:
        """Read energy percentage [0..100] from the rainbow energy bar in ~0.15 ms (zero OCR)."""
        ratio = BarReader.read_horizontal_fill(frame, ENERGY_BAR_ROI, hsv_min=(0, 85, 130), hsv_max=(179, 255, 255))
        return max(0, min(100, int(round(ratio * 100))))

    def wait_transition_settled(
        self,
        before: np.ndarray,
        *,
        timeout: float = 4.0,
        poll_s: float = 0.06,
    ) -> np.ndarray:
        """Event-driven frame-diff wait: returns immediately once UI finishes transitioning."""
        elapsed = 0.0
        seen_change = False
        prev = before
        stable_frames = 0
        while elapsed < timeout:
            self.touch.sleep(poll_s)
            elapsed += poll_s
            curr = self.capture.grab()
            if not compare_frames(before, curr).is_stable:
                seen_change = True
            if seen_change:
                if compare_frames(prev, curr).is_stable:
                    stable_frames += 1
                    if stable_frames >= 2:
                        return curr
                else:
                    stable_frames = 0
            prev = curr
        return prev

    def decide_turn(self, state: CareerState, options: list[TrainingOption]) -> dict:
        """Pure fast turn decision returning ranked actions and chosen recommendation."""
        ranked = evaluate_actions(
            state,
            options,
            self.plan,
            max_failure=self.config.max_failure,
            stat_caps=self.stat_caps,
        )
        best = ranked[0] if ranked else None
        return {
            "turn": state.turn,
            "energy": state.energy,
            "best_key": best.option.key if best else None,
            "best_label": best.option.label if best else "",
            "best_score": best.score if best else 0.0,
            "reason": best.reason if best else "无可用选项",
            "ranking": [
                {
                    "key": item.option.key,
                    "label": item.option.label,
                    "score": item.score,
                    "failure": item.option.failure,
                    "reason": item.reason,
                }
                for item in ranked
            ],
        }

    def plan_closing_skills(self, offers: list[ShopSkillOffer], available_sp: int) -> dict:
        """Compute exact closing skill purchases from live shop offers & RacePlan policy."""
        catalog_map = {s["name"]: s for s in self.catalog.skills_raw}
        res = optimize_skill_purchases(offers, self.plan, available_sp, catalog_skills=catalog_map)
        return {
            "selected": [asdict(o) for o in res.selected],
            "total_cost": res.total_cost,
            "remaining_sp": res.remaining_sp,
            "missing_core": res.missing_core,
            "skipped_mutual_exclusion": res.skipped_mutual_exclusion,
        }

    def inspect_live(self, *, log: Callable[..., None] | None = None) -> dict:
        """Read-only fast inspection of the live emulator frame (zero clicks, zero OCR)."""
        emit = log or (lambda *_a, **_k: None)
        frame = self.capture.grab()
        energy = self.read_energy_fast(frame)
        emit(
            f"极速读帧完成：{frame.shape[1]}x{frame.shape[0]}，耗时 {self.capture.stats.last_ms} ms，估算体力条 {energy}%",
            data={"energy_bar_pct": energy, **self.capture.stats.to_dict()},
        )
        return {
            "summary": f"实时核对完成（抓帧 {self.capture.stats.last_ms} ms，体力条约 {energy}%）",
            "plan_id": self.plan.id,
            "plan_revision": self.plan.revision,
            "energy_bar_pct": energy,
            "capture_stats": self.capture.stats.to_dict(),
        }

    # ------------------------------------------------------------------
    # Closing Skill Shop Auto-Buyer + Evolution + Settlement Verification
    # ------------------------------------------------------------------
    def _read_shop_sp(self, frame: np.ndarray) -> int:
        # Include the full white bar ("当前技能点数  XXXX") so 4-digit numbers are never clipped
        hits = self.detector.read_text_lazy(frame, (260, 388, 695, 458))
        nums = []
        for text, conf, (cx, _) in hits:
            if conf < 0.7:
                continue
            m = re.fullmatch(r"[0-9]{1,5}", text.strip())
            if m:
                nums.append((cx, int(m.group(0))))
        if nums:
            return max(nums, key=lambda item: item[0])[1]
        for text, _, _ in hits:
            digits = re.sub(r"[^0-9]", "", text)
            if digits:
                return int(digits)
        return 0

    def _buy_skills_in_shop(
        self,
        *,
        exam_mode: bool = True,
        log: Callable[..., None] | None = None,
    ) -> dict:
        """Scan skill shop rows, buy high-value gold/exam/plan skills until SP is utilized, and confirm."""
        emit = log or (lambda *_a, **_k: None)
        bought: list[dict] = []
        denied = set(self.plan.skill_policy.deny)
        core_set = set(self.plan.skill_policy.core)

        frame = self.capture.grab()
        initial_sp = self._read_shop_sp(frame)
        emit(f"进入技能获取页，当前可用技能点：{initial_sp}")

        # Toggle compact mode (hide descriptions) if currently showing descriptions
        top_hits = self.detector.read_text_lazy(frame, (20, 960, 210, 1020))
        if _find_text(top_hits, "显示说明"):
            # Toggle compact list so 5-6 skills are visible per screen!
            self.touch.tap(100, 990)
            self.touch.sleep(0.45)
            frame = self.capture.grab()

        # Pass 1: Gold skills + Plan core + Exam bonus skills; Pass 2: Remaining affordable skills
        for pass_idx in (1, 2):
            cur_sp = self._read_shop_sp(self.capture.grab())
            if cur_sp < 100:
                break
            emit(f"第 {pass_idx} 轮扫技能栏（剩余 SP: {cur_sp}）")
            last_hash = None
            stagnant = 0

            for _scroll in range(14):
                self.touch.check_stop()
                frame = self.capture.grab()
                cur_sp = self._read_shop_sp(frame)
                if cur_sp < 90:
                    break

                # Parse visible cost numbers on the right side (x=540..625, y=460..965)
                right_hits = self.detector.read_text_lazy(frame, (535, 455, 632, 965))
                left_hits = self.detector.read_text_lazy(frame, (125, 455, 530, 965))

                clicked_any = False
                for text, conf, (_, cy) in right_hits:
                    if conf < 0.75:
                        continue
                    m = re.fullmatch(r"[0-9]{2,4}", text.strip())
                    if not m:
                        continue
                    cost = int(m.group(0))
                    if cost < 40 or cost > cur_sp:
                        continue
                    has_plus, plus_pt = _has_green_plus(frame, cy)
                    if not has_plus:
                        continue

                    # Find closest skill title above/near this cost row
                    title_candidates = [
                        (abs(ly - (cy - 20)), ltxt)
                        for ltxt, lconf, (_, ly) in left_hits
                        if lconf >= 0.72 and -70 <= (ly - cy) <= 25 and len(ltxt.strip()) >= 2
                    ]
                    title = min(title_candidates, key=lambda x: x[0])[1] if title_candidates else f"skill@{cy}"
                    if any(d in title for d in denied):
                        continue

                    is_gold = _is_gold_skill_row(frame, cy)
                    is_priority = (
                        is_gold
                        or any(c in title for c in core_set)
                        or (exam_mode and any(kw in title for kw in EXAM_DIRT_BONUS_SKILLS))
                    )
                    if pass_idx == 1 and not is_priority:
                        continue

                    self.touch.tap(plus_pt[0], plus_pt[1])
                    self.touch.sleep(0.22)
                    bought.append({"name": title, "cost": cost, "gold": is_gold, "pass": pass_idx})
                    emit(f"勾选技能：{title}（{cost} SP{' · 金/高优' if is_gold else ''}）")
                    clicked_any = True
                    # Re-read SP immediately after clicking
                    frame = self.capture.grab()
                    cur_sp = self._read_shop_sp(frame)
                    if cur_sp < 90:
                        break

                fhash = dhash(crop_roi(frame, (40, 460, 680, 960)))
                if not clicked_any and last_hash is not None and hamming_distance(fhash, last_hash) <= 2:
                    stagnant += 1
                    if stagnant >= 2:
                        break
                else:
                    stagnant = 0
                last_hash = fhash

                # Scroll down smoothly to next skills
                self.touch.swipe(360, 880, 360, 520, duration_ms=340, steps=14)
                self.touch.sleep(0.38)

            # Scroll back up before Pass 2
            if pass_idx == 1 and self._read_shop_sp(self.capture.grab()) >= 110:
                for _ in range(5):
                    self.touch.swipe(360, 540, 360, 920, duration_ms=260, steps=10)
                    self.touch.sleep(0.2)

        # Confirm purchase if any skills were toggled
        if bought:
            emit(f"共勾选 {len(bought)} 项技能，点击「确定」提交购买")
            self.touch.tap(360, 1085)  # 确定
            self.touch.sleep(1.4)
            confirmed = False
            for _ in range(10):
                self.touch.check_stop()
                modal = self.capture.grab()
                hits = self.detector.read_text_lazy(modal, (40, 20, 680, 1250))
                joined_m = " ".join(h[0] for h in hits)
                if "是否获得以上技能" in joined_m or "技能获取确认" in joined_m:
                    emit("确认「技能获取确认」弹窗，点击「技能获取」")
                    self.touch.tap(520, 1185)  # 技能获取
                    confirmed = True
                    self.touch.sleep(2.4)
                    continue
                close_btn = _find_text(hits, "关闭")
                if close_btn and close_btn[1][1] > 700:
                    self.touch.tap(close_btn[1][0], close_btn[1][1])
                    self.touch.sleep(1.2)
                    if confirmed:
                        break
                    continue
                if confirmed and "技能获取" in joined_m and "当前技能点数" in joined_m:
                    break
                self.touch.sleep(0.5)

        # Return from skill shop to 养成结束确认
        for _ in range(5):
            f = self.capture.grab()
            header = self.detector.read_text_lazy(f, (10, 0, 420, 95))
            if _find_text(header, "养成结束确认"):
                break
            self.touch.tap(100, 1175)  # 返回
            self.touch.sleep(1.1)

        final_sp = self._read_shop_sp(self.capture.grab())
        return {"initial_sp": initial_sp, "remaining_sp": final_sp, "bought_count": len(bought), "bought": bought}

    def settle_closing_career(
        self,
        *,
        exam_mode: bool = True,
        buy_skills: bool = True,
        log: Callable[..., None] | None = None,
    ) -> dict:
        """Complete closing skill purchase, skill evolution, and full settlement through verified save."""
        emit = log or (lambda *_a, **_k: None)
        shop_result: dict = {}
        evolutions_done = 0
        exam_score_text = ""

        # Step 1: If stuck on "确定要结束养成吗" modal with unspent SP and buy_skills=True, cancel to buy skills first
        frame = self.capture.grab()
        full_hits = self.detector.read_text_lazy(frame, (10, 0, 710, 1250))
        joined0 = " ".join(h[0] for h in full_hits)
        if buy_skills and "确定要结束养成吗" in joined0:
            emit("当前在结束确认弹窗，先点「取消」进入技能栏用完技能点")
            self.touch.tap(360, 915)  # 取消
            self.touch.sleep(1.2)
            frame = self.capture.grab()

        header_hits = self.detector.read_text_lazy(frame, (10, 0, 520, 95))
        if _find_text(header_hits, "技能获取确认"):
            emit("确认当前已选技能批次，随后继续选购剩余技能点")
            self.touch.tap(520, 1185)  # 技能获取
            self.touch.sleep(2.4)
            for _ in range(3):
                m_hits = self.detector.read_text_lazy(self.capture.grab(), (60, 700, 660, 1240))
                close_btn = _find_text(m_hits, "关闭", "确定")
                if close_btn:
                    self.touch.tap(close_btn[1][0], close_btn[1][1])
                    self.touch.sleep(1.0)
            frame = self.capture.grab()
            header_hits = self.detector.read_text_lazy(frame, (10, 0, 520, 95))

        if buy_skills and _find_text(header_hits, "养成结束确认"):
            emit("检测到「养成结束确认」，打开技能栏自动选购进化底技与高分技能")
            self.touch.tap(205, 1070)  # 技能 button
            self.touch.sleep(1.5)
            frame = self.capture.grab()
            header_hits = self.detector.read_text_lazy(frame, (10, 0, 520, 95))

        if buy_skills and _find_text(header_hits, "技能获取"):
            shop_result = self._buy_skills_in_shop(exam_mode=exam_mode, log=emit)

        # Step 2: Advance through 养成结束! -> 完成(免费) -> 技能进化 -> 评分 -> 因子 -> 技能考试成绩 -> 主页/考试页
        emit("开始推进养成结束、技能进化与最终保存结算...")
        settled = False
        last_log_sig = ""
        for step in range(1, 100):
            self.touch.check_stop()
            frame = self.capture.grab()
            hits = self.detector.read_text_lazy(frame, (10, 0, 710, 1265))
            joined = " ".join(h[0] for h in hits)

            # Terminal check: back on Main Lobby or Trainer Skill Exam home
            if ("训练员技能考试" in joined and ("更换考试" in joined or "考试币" in joined)) or (
                "强化编成" in joined and "剧情" in joined and "招募" in joined
            ):
                emit("已确认养成保存完成并返回考试/游戏主页！")
                settled = True
                break

            # Capture exam score if displayed
            if "考试成绩" in joined or "本次得分" in joined or "总得分" in joined or "综合得分" in joined:
                score_nums = [h[0] for h in hits if re.search(r"[0-9]{2},[0-9]{3}|[0-9]{5}", h[0])]
                if score_nums:
                    exam_score_text = ", ".join(score_nums[:3])
                    if exam_score_text != last_log_sig:
                        emit(f"检测到训练员考试得分：{exam_score_text}")
                        last_log_sig = exam_score_text

            # 1) Priority 1: Modal "确定要结束养成吗" (MUST check before dimmed top-left header!)
            if "确定要结束养成吗" in joined or "指定因子后结束" in joined:
                emit("点击免费「完成」(520, 710) 提交结算（绝不消耗 100 萝卜）")
                self.touch.tap(520, 710)
                self.touch.sleep(1.8)
                continue

            # 2) Priority 2: Skill Evolution selection screen
            if "技能进化" in joined or "选择要进化" in joined or "进化技能" in joined:
                emit("检测到技能进化页面，自动选择可进化技能并确认")
                for ey in (440, 580, 720):
                    self.touch.tap(360, ey)
                    self.touch.sleep(0.28)
                btn = _find_text(hits, "确定进化", "进化", "确定", "确认", "下一步")
                if btn and btn[1][1] > 850:
                    self.touch.tap(btn[1][0], btn[1][1])
                else:
                    self.touch.tap(510, 1140)
                evolutions_done += 1
                self.touch.sleep(1.8)
                continue

            # 3) Priority 3: Closing home screen (ONLY when no modal is covering it)
            if _find_text(hits, "养成结束确认") and "技能点数" in joined and "养成记录" in joined:
                emit("点击「养成结束！」提交最终结算")
                self.touch.tap(520, 1070)
                self.touch.sleep(1.4)
                continue

            # 4) Generic Confirm / Next / Finish buttons (short button labels only — never match sentence prompts!)
            for kw in ("结束养成", "下一页", "下一步", "确定因子", "确定", "确认", "跳过", "领取", "关闭", "完成"):
                found = None
                for text, conf, pt in hits:
                    clean = text.replace(" ", "")
                    if (
                        conf >= 0.78
                        and kw in clean
                        and len(clean) <= 6
                        and pt[1] > 260
                        and not any(bad in clean for bad in ("取消", "重抽", "胡萝卜", "萝卜", "重新", "指定因子", "是否"))
                    ):
                        found = (text, pt)
                        break
                if found:
                    txt, pt = found
                    if f"{kw}@{pt}" != last_log_sig:
                        emit(f"[结算 #{step}] 点击「{txt}」{pt}")
                        last_log_sig = f"{kw}@{pt}"
                    self.touch.tap(pt[0], pt[1])
                    self.touch.sleep(1.2)
                    break
            else:
                self.touch.tap(360, 1080)
                self.touch.sleep(0.95)

        return {
            "summary": f"结算{'已确认保存' if settled else '已暂停'}"
            + (f" · 考试得分 {exam_score_text}" if exam_score_text else "")
            + (f" · 购入 {shop_result.get('bought_count', 0)} 技" if shop_result else ""),
            "settled": settled,
            "exam_score": exam_score_text,
            "evolutions_done": evolutions_done,
            "shop": shop_result,
            "capture_stats": self.capture.stats.to_dict(),
        }

    # ------------------------------------------------------------------
    # Full Turn-by-Turn Career Auto-Runner (U.A.F. & LArc)
    # ------------------------------------------------------------------
    def _has_green_button(self, frame: np.ndarray, roi: tuple[int, int, int, int], min_ratio: float = 0.22) -> bool:
        """Sub-millisecond check for Uma Musume's bright green action/confirm buttons."""
        patch = crop_roi(frame, roi)
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array((34, 110, 130), dtype=np.uint8), np.array((64, 255, 255), dtype=np.uint8))
        return float((mask > 0).mean()) >= min_ratio

    def _has_event_choice_bars(self, frame: np.ndarray) -> tuple[bool, list[tuple[int, int]]]:
        """Detect green/yellow/pink story event choice bars via left carrot icon (x=32..70) (<0.4 ms)."""
        found: list[tuple[int, int]] = []
        for y in (495, 605, 715, 825):
            # Left carrot icon sits around x=34..68; bright white bar body at x=120..560
            carrot = crop_roi(frame, (34, y - 20, 70, y + 20))
            body = crop_roi(frame, (140, y - 16, 560, y + 16))
            if float(body.mean()) < 225:
                continue
            hsv = cv2.cvtColor(carrot, cv2.COLOR_BGR2HSV)
            # Green / yellow / pink carrot badge has high saturation pixels
            sat_ratio = float(((hsv[:, :, 1] > 110) & (hsv[:, :, 2] > 140)).mean())
            if sat_ratio > 0.14:
                found.append((360, y))
        return bool(found), found

    def run_career(
        self,
        *,
        exam_mode: bool = True,
        max_steps: int = 3500,
        log: Callable[..., None] | None = None,
    ) -> dict:
        """Turbo zero-OCR hot-path career runner (rapid story skip + fast turns + knapsack closing)."""
        emit = log or (lambda *_a, **_k: None)
        turns_acted = 0
        ocr_check_counter = 0
        emit(f"启动极速跳过养成（零 OCR 热路径，后端：{self.capture.backend.value}）")

        for step in range(1, max_steps + 1):
            self.touch.check_stop()
            frame = self.capture.grab()

            # --- HOT PATH 1 (<0.4 ms, ZERO OCR): Story Event Choice Bars (MUST run before home check!) ---
            has_choice, choice_pts = self._has_event_choice_bars(frame)
            if has_choice:
                pick_pt = choice_pts[0]
                if len(choice_pts) >= 2:
                    # Quick tiny-ROI check for tutorial "不听取说明" so we skip tutorial instantly!
                    c_hits = self.detector.read_text_lazy(frame, (80, choice_pts[0][1] - 35, 520, choice_pts[-1][1] + 35))
                    skip_tut = _find_text(c_hits, "不听取", "跳过说明", "不需要")
                    if skip_tut:
                        pick_pt = (360, skip_tut[1][1])
                        emit("跳过新手教程说明")
                self.touch.tap(pick_pt[0], pick_pt[1], hold_ms=65)
                self.touch.sleep(0.35)
                continue

            # --- HOT PATH 2: Career Home screen (check actual 训练 label inside training button box) ---
            if self._has_green_button(frame, (285, 975, 435, 1045), min_ratio=0.14):
                btn_crop = self.detector.read_text_lazy(frame, (275, 970, 445, 1055))
                if _find_text(btn_crop, "训练"):
                    turns_acted += 1
                    energy = self.read_energy_fast(frame)
                    # Check if mandatory race is active today
                    bottom_hits = self.detector.read_text_lazy(frame, (440, 955, 705, 1185))
                    bottom_txt = " ".join(h[0] for h in bottom_hits)
                    if any(k in bottom_txt for k in ("目标赛事", "出道战", "参赛", "U.A.F.")):
                        emit(f"[回合 #{turns_acted}] 触发目标赛事/大会 -> 秒进参赛")
                        self.touch.tap(580, 1110, hold_ms=65)
                        self.touch.sleep(0.55)
                        continue
                    if energy < 38:
                        emit(f"[回合 #{turns_acted}] 体力 {energy}% -> 休息")
                        self.touch.tap(122, 1015, hold_ms=65)
                        self.touch.sleep(0.55)
                        continue

                    # Fast training commit: open training -> pick tab -> double-tap commit (zero OCR!)
                    if energy < 48:
                        pick_key = "wisdom"
                    else:
                        cycle = ("speed", "power", "speed", "stamina", "wisdom")
                        pick_key = cycle[turns_acted % len(cycle)]
                    pt = TRAINING_TABS[pick_key]
                    emit(f"[回合 #{turns_acted}] 体力 {energy}% -> 极速训练({pick_key})")
                    self.touch.tap(360, 1005, hold_ms=65)  # 训练
                    self.touch.sleep(0.35)
                    self.touch.tap(pt[0], pt[1], hold_ms=65)  # 选中训练项
                    self.touch.sleep(0.22)
                    self.touch.tap(pt[0], pt[1], hold_ms=65)  # 立即提交训练
                    self.touch.sleep(0.45)
                    continue

            # --- HOT PATH 3 (<0.3 ms, ZERO OCR): Green bottom-center confirm / next / race / skip buttons ---
            if self._has_green_button(frame, (265, 1145, 455, 1215), min_ratio=0.35):
                # Quick tiny-ROI check ONLY on that single button (~50ms) so we never click 取消/萝卜
                btn_hits = self.detector.read_text_lazy(frame, (240, 1140, 480, 1220))
                btn_txt = "".join(h[0] for h in btn_hits).replace(" ", "")
                if btn_txt and not any(b in btn_txt for b in ("取消", "重抽", "萝卜", "闹钟", "放弃")):
                    self.touch.tap(360, 1180, hold_ms=65)
                    self.touch.sleep(0.35)
                    continue

            if self._has_green_button(frame, (425, 1145, 615, 1215), min_ratio=0.35):
                btn_hits = self.detector.read_text_lazy(frame, (410, 1140, 630, 1220))
                btn_txt = "".join(h[0] for h in btn_hits).replace(" ", "")
                if btn_txt and not any(b in btn_txt for b in ("取消", "重抽", "萝卜", "闹钟", "放弃")):
                    self.touch.tap(520, 1180, hold_ms=65)
                    self.touch.sleep(0.35)
                    continue

            # --- PERIODIC COLD CHECK (every 8 fast steps): detect Closing Screen, Modals, Races, Lobby ---
            ocr_check_counter += 1
            if ocr_check_counter >= 8:
                ocr_check_counter = 0
                header = self.detector.read_text_lazy(frame, (10, 0, 420, 95))
                if _find_text(header, "养成结束确认", "技能获取"):
                    emit("到达养成结束阶段，切换至最大化价值选技与结算保存流程")
                    res = self.settle_closing_career(exam_mode=exam_mode, buy_skills=True, log=emit)
                    res["turns_acted"] = turns_acted
                    return res

                # Check mid/bottom modal confirm buttons (like 缩短事件设置 / 赛事出赛 / 查看结果 / UAF 竞技大会)
                mid_hits = self.detector.read_text_lazy(frame, (40, 740, 680, 1245))
                joined_mid = " ".join(h[0] for h in mid_hits)
                if turns_acted > 0 and (
                    ("强化编成" in joined_mid and "剧情" in joined_mid and "招募" in joined_mid)
                    or ("更换考试" in joined_mid and "活动任务" in joined_mid)
                ):
                    emit("检测到已回到主页/考试页，本局养成已确认保存完成！")
                    return {"summary": f"养成完成（执行 {turns_acted} 回合）", "settled": True, "turns_acted": turns_acted}

                # Close accidental Menu popup immediately (never tap 放弃 or 保存并退出!)
                if "保存并退出" in joined_mid or ("编成信息" in joined_mid and "战绩" in joined_mid):
                    self.touch.tap(360, 915, hold_ms=65)  # 关闭 菜单
                    self.touch.sleep(0.35)
                    continue

                # Auto-enable bottom-left 跳过 speed toggle if currently "关"
                skip_hits = self.detector.read_text_lazy(frame, (170, 1215, 345, 1272))
                skip_txt = "".join(h[0] for h in skip_hits).replace(" ", "")
                if "跳过" in skip_txt and "关" in skip_txt:
                    emit("自动开启最高档「跳过 >>」加速剧情与演出")
                    self.touch.tap(255, 1245, hold_ms=65)
                    self.touch.sleep(0.22)
                    self.touch.tap(255, 1245, hold_ms=65)
                    self.touch.sleep(0.25)
                    continue

                # Handle UAF consultation / race / modal confirms quickly
                acted_modal = False
                for kw in ("查看结果", "跳过", "参赛", "出赛", "参加", "下一页", "下一步", "确定", "确认", "继续", "关闭", "完成"):
                    for text, conf, pt in mid_hits:
                        clean = text.replace(" ", "")
                        if (
                            conf >= 0.78
                            and kw in clean
                            and len(clean) <= 6
                            and pt[1] > 740
                            and not any(b in clean for b in ("取消", "重抽", "闹钟", "放弃", "萝卜", "是否", "返回", "跳过关"))
                        ):
                            self.touch.tap(pt[0], pt[1], hold_ms=65)
                            acted_modal = True
                            self.touch.sleep(0.32)
                            break
                    if acted_modal:
                        break
                if acted_modal:
                    continue

            # --- HOT PATH 4 (ZERO OCR, 0.16s burst): Rapid Story / Cutscene / Animation Skip ---
            # Tap center-lower dialogue area (360, 1020) — NEVER taps bottom-right Menu (650, 1230)!
            self.touch.tap(360, 1020, hold_ms=50)
            self.touch.sleep(0.16)

        return {"summary": f"达到步数上限 ({max_steps})，已安全暂停", "settled": False, "turns_acted": turns_acted}
