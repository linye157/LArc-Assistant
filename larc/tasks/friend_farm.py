"""High-speed Friend Point & Crown (Legacy Parent) Farming Runner for Uma Musume CN.

All default 720x1280 coordinates, ROIs, and UI text tokens are live-calibrated on
Uma Musume CN Ver.2.6.0-11380 (LDPlayer 9 portrait 720x1280).

Solves two core bottlenecks of legacy macro tools (e.g., Jita's ~500 rounds/day ≈ 170 s/round):
1. Dual-purpose farming in a single career cycle:
   - Prioritizes borrowing the target friend's legacy parent (for daily Crown / 皇冠 quota,
     configurable e.g. 10 rounds) while simultaneously borrowing the target friend's support
     card (for Friend Points / 友情点).
   - Automatically detects daily parent rental exhaustion (`剩余0次` / `0/15` / `0/5`) or
     reaching `crown_rounds`, then either stops cleanly (`stop_after_crown=True`) or switches
     to own parent + target friend support card to keep farming Friend Points non-stop.
2. Event-driven ultra-fast loop (~25-40 s/round target):
   - Uses `FrameCapture` (PrintWindow ~12-15 ms) + `FastInput` (Win32 PostMessage ~65-70 ms)
     + `compare_frames` / `dhash` transition detection instead of blind multi-second sleeps.
   - Opens the career menu `(655, 1215)` as soon as Turn 1 HUD appears (without waiting out
     every opening story event!), taps 放弃 `(557, 559)` -> 放弃 `(517, 835)` -> straight back
     to Home -> immediately starts the next round.
   - Protected by `StateMachine` per-state visit caps, dHash stall circuit breaker,
     consecutive-failure circuit breaker, F8/API emergency stop, and strict zero-jewel TP guard.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable, Literal

import numpy as np
from pydantic import BaseModel, Field

from ..engine.capture import FrameCapture
from ..engine.detector import Detector, compare_frames, dhash, hamming_distance
from ..engine.fsm import FSMResult, FSMState, StateMachine
from ..engine.input import FastInput, StopRequested


# Jita baseline for comparison (~508 rounds/day ≈ 170.0 s/round)
JITA_BASELINE_ROUND_SEC = 170.0
FRIEND_POINTS_PER_BORROW = 10

# Live-calibrated 720x1280 portrait coordinates on Uma Musume CN Ver.2.6.0-11380
# Can be overridden per-key via `FriendFarmConfig.coords`.
DEFAULT_FARM_COORDS: dict[str, tuple[int, int]] = {
    # Home & career setup flow
    "home_career": (550, 1065),            # 主页右下角「养成」大按钮中心
    "next_btn": (357, 1079),               # 剧本/角色/继承页底部「继续」主按钮
    "career_mode_normal": (350, 480),      # 「选择养成模式」弹窗 -> 普通模式
    "career_mode_ok": (517, 919),          # 「选择养成模式」弹窗 -> 确定
    "event_jump_close": (202, 835),        # 限时活动跳转弹窗 -> 关闭
    "borrow_parent_slot": (530, 891),      # 「选择继承优俊少女」第2人「更改」按钮
    "own_parent_tab": (190, 658),          # 继承抽屉「优俊少女名人堂」(自有)页签
    "rental_parent_tab": (530, 657),       # 继承抽屉「出借」(好友种马)页签
    "rental_first_item": (222, 778),       # 「出借」页签第1位好友种马头像（0位为移除）
    "own_first_item": (490, 778),          # 「优俊少女名人堂」首个可选自有种马
    "modal_ok": (356, 1079),               # 继承抽屉底部「确定」按钮
    "borrow_parent_ok": (518, 835),        # 借用种马二次确认弹窗「确定」按钮
    "borrow_support_slot": (573, 680),     # 「协助卡编成」第6格（好友协助卡槽位）
    "support_first_item": (360, 295),      # 「选择好友协助卡」列表第1行（关注大号）
    "start_career_btn": (360, 1079),       # 「协助卡编成」底部「开始养成！」按钮
    "confirm_start_btn": (511, 1182),      # 「最终确认」弹窗右下「开始养成！」按钮
    # Opening skip & fast give-up flow
    "shorten_event_ok": (360, 919),        # 「缩短事件设置」弹窗「确定」按钮
    "intro_advance_tap": (360, 1020),      # 开场继承/对话中性快进点击区（绝不误触右下角菜单）
    "intro_skip_btn": (360, 1020),         # 开场剧情快进点（不误点菜单）
    "intro_skip_confirm": (518, 835),      # 跳过确认弹窗「确定」按钮
    "career_menu_btn": (655, 1215),        # 育成界面右下角「菜单」按钮（第1回合事件期间即可直开）
    "menu_give_up_btn": (557, 559),        # 「菜单」弹窗内「放弃」按钮
    "give_up_confirm_btn": (517, 835),     # 「即将放弃养成」二次确认弹窗「放弃」按钮（确认后直返主页）
    "give_up_done_btn": (360, 835),        # 兜底放弃结算弹窗「确定」按钮
    "resume_give_up_btn": (202, 835),      # 未完成养成恢复弹窗「放弃」按钮
    # TP guard (NEVER taps jewel/carrot buttons!)
    "tp_cancel_btn": (202, 835),           # 训练值(TP)不足弹窗「取消」按钮
    "tp_bottle_use_btn": (555, 620),       # 活力饮料/TP回复药「使用」按钮
    "tp_bottle_confirm_btn": (518, 835),   # 使用恢复药二次确认「确定」按钮
}

# Live-calibrated 720x1280 cropped ROIs for lazy cached OCR
DEFAULT_FARM_ROIS: dict[str, tuple[int, int, int, int]] = {
    "header": (20, 10, 700, 215),          # 覆盖顶部 y=65 (选择好友协助卡/最终确认) 与 y=177 (选择剧本/角色/继承/协助卡编成)
    "modal": (40, 260, 680, 960),          # 居中弹窗正文与按钮区（菜单/放弃/选择养成模式/借用确认/TP不足）
    "drawer": (30, 620, 700, 1030),        # 继承抽屉页签（优俊少女名人堂/出借/剩余XX次）与好友种马区
    "bottom": (20, 1030, 700, 1275),       # 底部主按钮与导航栏（养成/继续/开始养成！/最终确认/强化编成/主页）
    "friend_list": (30, 190, 690, 1060),   # 好友协助卡滚动列表（第1行 y≈245-350，行距 ~175px）
}

RENTAL_EXHAUSTED_TOKENS: tuple[str, ...] = (
    "剩余0次",
    "0/15",
    "0/10",
    "0/5",
    "今日剩余0",
    "已达上限",
    "借用次数不足",
    "租赁次数已用完",
    "租赁次数不足",
    "明日再试",
)

TP_INSUFFICIENT_TOKENS: tuple[str, ...] = (
    "训练值不足",
    "恢复训练值",
    "TP不足",
    "恢复TP",
    "TP回复",
    "体力不足",
)

JEWEL_GUARD_TOKENS: tuple[str, ...] = (
    "萝卜",
    "宝石",
    "付费",
    "购买",
)

BOTTLE_SAFE_TOKENS: tuple[str, ...] = (
    "活力饮料",
    "TP回复药",
    "恢复药",
    "体力药",
)


class FriendFarmConfig(BaseModel):
    """Configuration for high-speed Crown + Friend Point farming."""

    target_trainer_id: str = Field(default="", description="目标大号训练员 ID（本地可选标识，不写进日志）")
    target_friend_name: str = Field(default="", description="目标好友昵称关键词（留空且首行直选最快）")
    total_rounds: int = Field(default=100, ge=1, le=50000, description="计划总刷取轮数")
    crown_rounds: int = Field(default=10, ge=0, le=50, description="优先借种马刷皇冠次数（0 表示不刷皇冠）")
    stop_after_crown: bool = Field(default=False, description="刷完皇冠次数后是否停止")
    borrow_support_every_round: bool = Field(default=True, description="每轮借用目标好友支援卡刷友情点")
    prioritize_crown_first: bool = Field(default=True, description="优先执行皇冠+友情点双刷轮次")
    fast_select_first_friend: bool = Field(
        default=True,
        description="借用列表直接选第一行（适合小号仅关注目标大号或已置顶，零 OCR 极速直选）",
    )
    tp_restore_mode: Literal["stop", "bottle_only"] = Field(
        default="stop",
        description="训练值(TP)不足时的安全策略：stop 立即安全停止；bottle_only 仅使用免费活力饮料（严禁花宝石）",
    )
    use_last_preset: bool = Field(default=True, description="沿用上次剧本/角色/卡组以最大化单轮速度")
    hold_ms: int = Field(default=70, ge=30, le=160, description="Win32 点击按住时长（Unity 建议 65-75ms）")
    poll_interval_s: float = Field(default=0.12, ge=0.02, le=0.5, description="帧差事件轮询间隔（秒）")
    transition_timeout_s: float = Field(default=5.0, ge=0.5, le=30.0, description="单步 UI 转场超时（秒）")
    intro_skip_interval_s: float = Field(default=0.22, ge=0.05, le=1.0, description="开场动画快进间隔（秒）")
    intro_skip_timeout_s: float = Field(default=22.0, ge=1.0, le=60.0, description="开场动画跳过最大超时（秒）")
    max_steps_per_round: int = Field(default=90, ge=12, le=200, description="单轮 FSM 最大步数熔断")
    max_stalls_per_round: int = Field(default=12, ge=2, le=30, description="单轮同画面停滞熔断阈值")
    max_unknown_per_round: int = Field(default=45, ge=5, le=120, description="单轮连续未知画面熔断阈值（覆盖场景切换动画）")
    max_consecutive_failures: int = Field(default=3, ge=1, le=10, description="连续失败轮数熔断")
    max_friend_scrolls: int = Field(default=3, ge=0, le=10, description="按昵称查找好友时的最大翻页次数")
    coords: dict[str, tuple[int, int]] = Field(default_factory=dict, description="自定义 720x1280 覆盖坐标")

    @property
    def effective_total_rounds(self) -> int:
        if self.stop_after_crown and self.crown_rounds > 0:
            return min(self.total_rounds, self.crown_rounds)
        return self.total_rounds

    def coord(self, key: str) -> tuple[int, int]:
        if key in self.coords:
            pt = self.coords[key]
            return (int(pt[0]), int(pt[1]))
        return DEFAULT_FARM_COORDS[key]


@dataclass
class FriendFarmStats:
    """Live telemetry & yield projections for Friend Point / Crown farming."""

    target_rounds: int = 0
    target_crown_rounds: int = 0
    completed_rounds: int = 0
    crown_rounds_done: int = 0
    friend_point_rounds_done: int = 0
    failed_rounds: int = 0
    consecutive_failures: int = 0
    crown_quota_exhausted: bool = False
    tp_exhausted: bool = False
    round_durations_sec: list[float] = field(default_factory=list)
    elapsed_sec: float = 0.0

    @property
    def avg_round_sec(self) -> float:
        if not self.round_durations_sec:
            return 0.0
        return round(sum(self.round_durations_sec) / len(self.round_durations_sec), 2)

    @property
    def last_round_sec(self) -> float:
        if not self.round_durations_sec:
            return 0.0
        return round(self.round_durations_sec[-1], 2)

    @property
    def fastest_round_sec(self) -> float:
        if not self.round_durations_sec:
            return 0.0
        return round(min(self.round_durations_sec), 2)

    @property
    def estimated_daily_rounds(self) -> int:
        avg = self.avg_round_sec
        if avg <= 0.0:
            return 0
        return int(round(86400.0 / avg))

    @property
    def estimated_daily_fp(self) -> int:
        return self.estimated_daily_rounds * FRIEND_POINTS_PER_BORROW

    @property
    def speedup_vs_jita(self) -> float:
        avg = self.avg_round_sec
        if avg <= 0.0:
            return 0.0
        return round(JITA_BASELINE_ROUND_SEC / avg, 2)

    def record_success(self, duration_sec: float, *, borrowed_crown: bool, borrowed_support: bool) -> None:
        self.completed_rounds += 1
        self.consecutive_failures = 0
        if borrowed_crown:
            self.crown_rounds_done += 1
        if borrowed_support:
            self.friend_point_rounds_done += 1
        self.round_durations_sec.append(max(0.01, round(duration_sec, 3)))

    def record_failure(self) -> None:
        self.failed_rounds += 1
        self.consecutive_failures += 1

    def to_dict(self) -> dict:
        return {
            "target_rounds": self.target_rounds,
            "target_crown_rounds": self.target_crown_rounds,
            "completed_rounds": self.completed_rounds,
            "crown_rounds_done": self.crown_rounds_done,
            "friend_point_rounds_done": self.friend_point_rounds_done,
            "failed_rounds": self.failed_rounds,
            "consecutive_failures": self.consecutive_failures,
            "crown_quota_exhausted": self.crown_quota_exhausted,
            "tp_exhausted": self.tp_exhausted,
            "avg_round_sec": self.avg_round_sec,
            "last_round_sec": self.last_round_sec,
            "fastest_round_sec": self.fastest_round_sec,
            "estimated_daily_rounds": self.estimated_daily_rounds,
            "estimated_daily_fp": self.estimated_daily_fp,
            "speedup_vs_jita": self.speedup_vs_jita,
            "elapsed_sec": round(self.elapsed_sec, 2),
            "recent_durations_sec": self.round_durations_sec[-20:],
        }


class FriendFarmRunner:
    """Event-driven, loop-proof runner for Crown + Friend Point farming."""

    def __init__(
        self,
        capture: FrameCapture,
        touch: FastInput,
        detector: Detector,
        config: FriendFarmConfig | None = None,
        *,
        page_classifier: Callable[[np.ndarray, dict], str | None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.capture = capture
        self.touch = touch
        self.detector = detector
        self.config = config or FriendFarmConfig()
        self._page_classifier = page_classifier
        self._clock = clock or time.monotonic
        self.stats = FriendFarmStats(
            target_rounds=self.config.effective_total_rounds,
            target_crown_rounds=self.config.crown_rounds,
        )

    # ------------------------------------------------------------------
    # Event-driven transition primitives (zero hardcoded multi-sec sleep)
    # ------------------------------------------------------------------

    def wait_transition(
        self,
        before: np.ndarray,
        *,
        timeout: float | None = None,
        poll_s: float | None = None,
        roi: tuple[int, int, int, int] | None = None,
        stable_needed: int = 2,
    ) -> np.ndarray:
        """Wait until the screen changes from `before` and visually settles."""
        limit = self.config.transition_timeout_s if timeout is None else timeout
        step = self.config.poll_interval_s if poll_s is None else poll_s
        before_hash = dhash(before)
        prev = before
        prev_hash = before_hash
        seen_change = False
        stable = 0
        start = self._clock()

        while (self._clock() - start) < limit:
            self.touch.sleep(step)
            curr = self.capture.grab()
            curr_hash = dhash(curr)

            if not seen_change:
                if hamming_distance(before_hash, curr_hash) > 2 or not compare_frames(before, curr, roi=roi).is_stable:
                    seen_change = True
                    stable = 0
            else:
                if hamming_distance(prev_hash, curr_hash) <= 2 and compare_frames(prev, curr, roi=roi).is_stable:
                    stable += 1
                    if stable >= stable_needed:
                        return curr
                else:
                    stable = 0

            prev = curr
            prev_hash = curr_hash
        return prev

    def tap_coord(self, key_or_point: str | tuple[int, int]) -> tuple[int, int]:
        pt = self.config.coord(key_or_point) if isinstance(key_or_point, str) else (int(key_or_point[0]), int(key_or_point[1]))
        self.touch.tap(pt[0], pt[1], hold_ms=self.config.hold_ms)
        return pt

    def tap_and_wait(
        self,
        key_or_point: str | tuple[int, int],
        *,
        before: np.ndarray | None = None,
        roi: tuple[int, int, int, int] | None = None,
        timeout: float | None = None,
    ) -> np.ndarray:
        ref = before if before is not None else self.capture.grab()
        self.tap_coord(key_or_point)
        return self.wait_transition(ref, timeout=timeout, roi=roi)

    # ------------------------------------------------------------------
    # Page & state detection (pluggable; cropped-ROI lazy cached OCR)
    # ------------------------------------------------------------------

    def _read_roi_texts(self, frame: np.ndarray, roi_name: str) -> list[tuple[str, float, tuple[int, int]]]:
        return self.detector.read_text_lazy(frame, DEFAULT_FARM_ROIS[roi_name])

    def is_rental_exhausted(self, frame: np.ndarray) -> bool:
        hits = self._read_roi_texts(frame, "drawer") + self._read_roi_texts(frame, "modal")
        joined = " ".join(h[0] for h in hits)
        return any(tok in joined for tok in RENTAL_EXHAUSTED_TOKENS)

    def classify_page(self, frame: np.ndarray, ctx: dict) -> str | None:
        """Identify current page along the live-calibrated Uma Musume CN farm loop."""
        if self._page_classifier is not None:
            return self._page_classifier(frame, ctx)

        modal_hits = self._read_roi_texts(frame, "modal")
        modal_text = " ".join(h[0] for h in modal_hits)

        # 1. Highest-priority safety & confirmation modals
        if any(tok in modal_text for tok in TP_INSUFFICIENT_TOKENS):
            return "tp_insufficient"
        if any(tok in modal_text for tok in ("即将放弃养成", "当前数据会被删除", "确定要放弃", "放弃本次养成")):
            return "give_up_confirm"
        if any(tok in modal_text for tok in ("已放弃", "放弃完成")):
            return "give_up_result"
        if "放弃" in modal_text and any(tok in modal_text for tok in ("保存并退出", "选项", "编成信息", "战绩", "设置")):
            return "career_menu_modal"
        if "选择养成模式" in modal_text and "普通模式" in modal_text:
            return "career_mode_modal"
        if "是否跳转至活动首页" in modal_text:
            return "event_jump_modal"
        if "今日剩余借用次数" in modal_text and "确定" in modal_text and "取消" in modal_text:
            return "borrow_parent_confirm"
        if "缩短事件设置" in modal_text and "确定" in modal_text:
            return "shorten_event_modal"
        if any(tok in modal_text for tok in ("未完成的养成", "继续养成", "恢复养成")):
            return "resume_career_modal"
        if "跳过" in modal_text and any(tok in modal_text for tok in ("剧情", "对话")) and "确定" in modal_text:
            return "intro_skip_confirm"

        # 2. Header + bottom bar routing (calibrated on CN Ver.2.6.0-11380)
        header_hits = self._read_roi_texts(frame, "header")
        bottom_hits = self._read_roi_texts(frame, "bottom")
        header_text = " ".join(h[0] for h in header_hits)
        bottom_text = " ".join(h[0] for h in bottom_hits)

        if "最终确认" in header_text or (
            any(tok in bottom_text for tok in ("消耗", "训练值", "TP")) and "开始养成" in bottom_text
        ):
            return "career_confirm"
        if any(tok in header_text for tok in ("选择好友协助卡", "选择协助", "好友支援", "协助支援卡")):
            return "borrow_support_list"
        if any(tok in header_text for tok in ("协助卡编成", "支援卡编组", "编组支援卡")) or "开始养成" in bottom_text:
            return "support_select"
        if any(tok in header_text for tok in ("选择继承优俊少女", "继承优俊少女", "选择继承")):
            drawer_hits = self._read_roi_texts(frame, "drawer")
            drawer_text = " ".join(h[0] for h in drawer_hits)
            if "优俊少女名人堂" in drawer_text or "出借" in drawer_text:
                if "第1人" not in drawer_text:
                    return "borrow_parent_list"
            return "parent_select"
        if any(tok in header_text for tok in ("选择养成优俊少女", "选择育成", "育成优俊少女")):
            return "trainee_select"
        if any(tok in header_text for tok in ("选择剧本", "剧本选择")):
            return "scenario_select"

        # In-career HUD: once Turn 1 header ("初级出道前" / "回合" / "体力") OR main buttons appear,
        # bottom-right menu (655, 1215) is immediately clickable to Give Up!
        if (
            ("养成" in header_text and any(tok in header_text for tok in ("回合", "目标", "体力", "出道前")))
            or ("训练" in bottom_text and any(tok in bottom_text for tok in ("休息", "外出", "技能", "比赛", "菜单")))
        ):
            return "career_main"
        if "养成" in bottom_text and any(tok in bottom_text for tok in ("强化编成", "强化编队", "赛事", "招募", "扭蛋", "剧情", "主页")):
            return "home"
        if ctx.get("career_started") and not ctx.get("gave_up"):
            return "intro_cutscene"
        return None

    def find_friend_in_list(
        self,
        frame: np.ndarray,
        *,
        list_kind: Literal["parent", "support"],
    ) -> tuple[int, int] | None:
        """Locate the target friend row (0ms fast-path on first item, or cropped OCR search)."""
        default_key = "rental_first_item" if list_kind == "parent" else "support_first_item"
        if self.config.fast_select_first_friend and not self.config.target_friend_name:
            return self.config.coord(default_key)

        keyword = self.config.target_friend_name.strip()
        if not keyword:
            return self.config.coord(default_key)

        roi_key = "drawer" if list_kind == "parent" else "friend_list"
        curr = frame
        for scroll_idx in range(self.config.max_friend_scrolls + 1):
            hits = self._read_roi_texts(curr, roi_key)
            for text, conf, pt in hits:
                if conf >= 0.65 and keyword in text:
                    return pt
            if scroll_idx < self.config.max_friend_scrolls:
                before = curr
                self.touch.swipe(360, 900, 360, 420, duration_ms=220, steps=8)
                curr = self.wait_transition(before, timeout=1.5)
        return None

    def should_borrow_crown(self) -> bool:
        if self.config.crown_rounds <= 0:
            return False
        if self.stats.crown_quota_exhausted:
            return False
        return self.stats.crown_rounds_done < self.config.crown_rounds

    # ------------------------------------------------------------------
    # Single-round StateMachine execution
    # ------------------------------------------------------------------

    def run_single_round(
        self,
        round_index: int,
        *,
        log: Callable[..., None] | None = None,
    ) -> FSMResult:
        """Execute one complete farm cycle inside an anti-loop `StateMachine`."""
        emit = log or (lambda *_a, **_k: None)
        need_crown = self.should_borrow_crown()

        ctx: dict = {
            "round_index": round_index,
            "need_crown": need_crown,
            "crown_borrowed": False,
            "support_borrowed": False,
            "parent_step_done": False,
            "rental_tab_opened": False,
            "support_step_done": False,
            "career_started": False,
            "gave_up": False,
            "intro_started_at": None,
            "result": {},
        }

        def _match(target: str) -> Callable[[np.ndarray, dict], bool]:
            def _fn(frame: np.ndarray, state_ctx: dict) -> bool:
                if state_ctx.get("_cached_frame_id") != id(frame):
                    state_ctx["_cached_frame_id"] = id(frame)
                    state_ctx["_cached_page"] = self.classify_page(frame, state_ctx)
                return state_ctx["_cached_page"] == target

            return _fn

        def _on_tp_insufficient(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            if self.config.tp_restore_mode == "bottle_only":
                hits = self._read_roi_texts(frame, "modal")
                joined = " ".join(h[0] for h in hits)
                has_bottle = any(tok in joined for tok in BOTTLE_SAFE_TOKENS)
                has_jewel_only = any(tok in joined for tok in JEWEL_GUARD_TOKENS) and not has_bottle
                if has_bottle and not has_jewel_only:
                    emit(f"[第 {round_index} 轮] 训练值(TP)不足，使用免费活力饮料恢复（绝不消耗宝石）")
                    after_use = self.tap_and_wait("tp_bottle_use_btn", before=frame, timeout=2.5)
                    self.tap_and_wait("tp_bottle_confirm_btn", before=after_use, timeout=2.5)
                    return "use_tp_bottle", None

            self.tap_coord("tp_cancel_btn")
            self.stats.tp_exhausted = True
            return "tp_stop", FSMResult(
                "blocked",
                "训练值(TP)不足，已按零宝石安全策略停止刷取",
                0,
                data={"tp_exhausted": True, "round_index": round_index},
            )

        def _on_home(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            if state_ctx["gave_up"]:
                state_ctx["result"] = {
                    "round_index": round_index,
                    "crown_borrowed": state_ctx["crown_borrowed"],
                    "support_borrowed": state_ctx["support_borrowed"],
                    "crown_quota_exhausted": self.stats.crown_quota_exhausted,
                }
                return "round_done", FSMResult(
                    "completed",
                    f"第 {round_index} 轮完成（皇冠={state_ctx['crown_borrowed']}，友情点={state_ctx['support_borrowed']}）",
                    0,
                    data=state_ctx["result"],
                )
            self.tap_and_wait("home_career", before=frame, timeout=self.config.transition_timeout_s)
            return "enter_career", None

        def _on_scenario(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("next_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "scenario_next", None

        def _on_career_mode_modal(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_coord("career_mode_normal")
            self.touch.sleep(0.18)
            self.tap_and_wait("career_mode_ok", before=frame, timeout=self.config.transition_timeout_s)
            return "select_normal_mode", None

        def _on_event_jump_modal(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("event_jump_close", before=frame, timeout=2.5)
            return "close_event_jump", None

        def _on_trainee(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("next_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "trainee_next", None

        def _on_parent_select(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            if state_ctx["need_crown"] and not state_ctx["parent_step_done"]:
                if self.is_rental_exhausted(frame):
                    self.stats.crown_quota_exhausted = True
                    state_ctx["need_crown"] = False
                    emit(f"[第 {round_index} 轮] 今日种马出借次数已用尽，自动切换为仅刷友情点")
                    if self.config.stop_after_crown:
                        return "crown_exhausted_stop", FSMResult(
                            "completed",
                            "今日皇冠借种马次数已达上限，按配置停止",
                            0,
                            data={"crown_quota_exhausted": True, "stopped_early": True},
                        )
                else:
                    self.tap_and_wait("borrow_parent_slot", before=frame, timeout=self.config.transition_timeout_s)
                    return "open_borrow_parent", None

            self.tap_and_wait("next_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "parent_next", None

        def _on_borrow_parent_list(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            if self.is_rental_exhausted(frame):
                self.stats.crown_quota_exhausted = True
                state_ctx["need_crown"] = False
                state_ctx["parent_step_done"] = True
                emit(f"[第 {round_index} 轮] 继承抽屉显示今日出借次数为 0，切回自有种马")
                after_tab = self.tap_and_wait("own_parent_tab", before=frame, timeout=2.5)
                after_pick = self.tap_and_wait("own_first_item", before=after_tab, timeout=2.0)
                self.tap_and_wait("modal_ok", before=after_pick, timeout=2.5)
                if self.config.stop_after_crown:
                    return "crown_exhausted_stop", FSMResult(
                        "completed",
                        "今日皇冠借种马次数已用尽，按配置停止",
                        0,
                        data={"crown_quota_exhausted": True, "stopped_early": True},
                    )
                return "fallback_own_parent", None

            curr = frame
            if not state_ctx["rental_tab_opened"]:
                curr = self.tap_and_wait("rental_parent_tab", before=frame, timeout=2.0)
                state_ctx["rental_tab_opened"] = True

            pt = self.find_friend_in_list(curr, list_kind="parent")
            if pt is None:
                return "friend_parent_missing", FSMResult(
                    "blocked",
                    f"好友种马列表未找到目标「{self.config.target_friend_name}」",
                    0,
                    data={"missing_friend": self.config.target_friend_name},
                )
            after_pick = self.tap_and_wait(pt, before=curr, timeout=2.5)
            # Confirm drawer selection if still inside borrow_parent_list
            if self.classify_page(after_pick, state_ctx) == "borrow_parent_list":
                self.tap_and_wait("modal_ok", before=after_pick, timeout=2.5)
            state_ctx["crown_borrowed"] = True
            state_ctx["parent_step_done"] = True
            return "pick_borrow_parent", None

        def _on_borrow_parent_confirm(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("borrow_parent_ok", before=frame, timeout=self.config.transition_timeout_s)
            state_ctx["crown_borrowed"] = True
            state_ctx["parent_step_done"] = True
            return "confirm_borrow_parent", None

        def _on_support_select(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            if self.config.borrow_support_every_round and not state_ctx["support_step_done"]:
                self.tap_and_wait("borrow_support_slot", before=frame, timeout=self.config.transition_timeout_s)
                return "open_borrow_support", None

            self.tap_and_wait("start_career_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "click_start_career", None

        def _on_borrow_support_list(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            pt = self.find_friend_in_list(frame, list_kind="support")
            if pt is None:
                return "friend_support_missing", FSMResult(
                    "blocked",
                    f"好友协助卡列表未找到目标「{self.config.target_friend_name}」",
                    0,
                    data={"missing_friend": self.config.target_friend_name},
                )
            self.tap_and_wait(pt, before=frame, timeout=self.config.transition_timeout_s)
            state_ctx["support_borrowed"] = True
            state_ctx["support_step_done"] = True
            return "pick_borrow_support", None

        def _on_career_confirm(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("confirm_start_btn", before=frame, timeout=self.config.transition_timeout_s)
            state_ctx["career_started"] = True
            state_ctx["intro_started_at"] = self._clock()
            return "confirm_start", None

        def _on_shorten_event_modal(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("shorten_event_ok", before=frame, timeout=2.5)
            return "confirm_shorten_events", None

        def _on_intro_cutscene(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            if state_ctx["intro_started_at"] is None:
                state_ctx["intro_started_at"] = self._clock()
            if (self._clock() - state_ctx["intro_started_at"]) > self.config.intro_skip_timeout_s:
                return "intro_timeout", FSMResult(
                    "skipped",
                    f"开场动画跳过超过 {self.config.intro_skip_timeout_s:.1f}s，触发超时保护",
                    0,
                    data={"round_index": round_index},
                )
            self.tap_coord("intro_skip_btn")
            self.touch.sleep(self.config.intro_skip_interval_s)
            return "tap_skip_intro", None

        def _on_intro_skip_confirm(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("intro_skip_confirm", before=frame, timeout=3.0)
            return "confirm_skip_intro", None

        def _on_career_main(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            state_ctx["career_started"] = True
            self.tap_and_wait("career_menu_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "open_career_menu", None

        def _on_career_menu_modal(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("menu_give_up_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "click_give_up", None

        def _on_give_up_confirm(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            self.tap_and_wait("give_up_confirm_btn", before=frame, timeout=self.config.transition_timeout_s)
            state_ctx["gave_up"] = True
            return "confirm_give_up", None

        def _on_give_up_result(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            state_ctx["gave_up"] = True
            self.tap_and_wait("give_up_done_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "dismiss_give_up_result", None

        def _on_resume_career_modal(frame: np.ndarray, state_ctx: dict) -> tuple[str, FSMResult | None]:
            emit(f"[第 {round_index} 轮] 检测到未完成养成弹窗，执行快速放弃以复位循环")
            self.tap_and_wait("resume_give_up_btn", before=frame, timeout=self.config.transition_timeout_s)
            return "resume_give_up", None

        states = [
            FSMState("tp_insufficient", _match("tp_insufficient"), _on_tp_insufficient, max_visits=2, priority=100),
            FSMState("give_up_confirm", _match("give_up_confirm"), _on_give_up_confirm, max_visits=3, priority=92),
            FSMState("give_up_result", _match("give_up_result"), _on_give_up_result, max_visits=3, priority=90),
            FSMState("career_menu_modal", _match("career_menu_modal"), _on_career_menu_modal, max_visits=3, priority=88),
            FSMState("borrow_parent_confirm", _match("borrow_parent_confirm"), _on_borrow_parent_confirm, max_visits=3, priority=86),
            FSMState("shorten_event_modal", _match("shorten_event_modal"), _on_shorten_event_modal, max_visits=3, priority=84),
            FSMState("career_mode_modal", _match("career_mode_modal"), _on_career_mode_modal, max_visits=3, priority=83),
            FSMState("event_jump_modal", _match("event_jump_modal"), _on_event_jump_modal, max_visits=3, priority=82),
            FSMState("resume_career_modal", _match("resume_career_modal"), _on_resume_career_modal, max_visits=2, priority=81),
            FSMState("intro_skip_confirm", _match("intro_skip_confirm"), _on_intro_skip_confirm, max_visits=3, priority=80),
            FSMState("career_confirm", _match("career_confirm"), _on_career_confirm, max_visits=3, priority=75),
            FSMState("borrow_parent_list", _match("borrow_parent_list"), _on_borrow_parent_list, max_visits=3, priority=70),
            FSMState("borrow_support_list", _match("borrow_support_list"), _on_borrow_support_list, max_visits=3, priority=70),
            FSMState("career_main", _match("career_main"), _on_career_main, max_visits=4, priority=65),
            FSMState("support_select", _match("support_select"), _on_support_select, max_visits=4, priority=60),
            FSMState("parent_select", _match("parent_select"), _on_parent_select, max_visits=4, priority=55),
            FSMState("trainee_select", _match("trainee_select"), _on_trainee, max_visits=3, priority=50),
            FSMState("scenario_select", _match("scenario_select"), _on_scenario, max_visits=3, priority=45),
            FSMState("home", _match("home"), _on_home, max_visits=4, priority=40),
            FSMState("intro_cutscene", _match("intro_cutscene"), _on_intro_cutscene, max_visits=30, priority=10),
        ]

        fsm = StateMachine(
            name=f"friend_farm_r{round_index}",
            states=states,
            max_steps=self.config.max_steps_per_round,
            max_stalls=self.config.max_stalls_per_round,
            max_unknown=self.config.max_unknown_per_round,
            poll_interval=self.config.poll_interval_s,
        )
        return fsm.run(
            self.capture.grab,
            ctx=ctx,
            check_stop=self.touch.check_stop,
            on_trace=(
                lambda t: emit(
                    f"[刷友情点 R{round_index}] #{t.step} {t.state} -> {t.action} ({t.elapsed_ms:.1f}ms)"
                )
                if t.action != "tap_skip_intro" or t.step % 4 == 0
                else None
            ),
            sleep_fn=self.touch.sleep,
        )

    # ------------------------------------------------------------------
    # Outer high-speed farming loop + telemetry dashboard output
    # ------------------------------------------------------------------

    def run(self, *, log: Callable[..., None] | None = None) -> dict:
        """Run the configured Crown + Friend Point farming session."""
        emit = log or (lambda *_a, **_k: None)
        run_started = self._clock()
        self.stats = FriendFarmStats(
            target_rounds=self.config.effective_total_rounds,
            target_crown_rounds=self.config.crown_rounds,
        )

        emit(
            f"启动极速刷友情点/皇冠：计划 {self.config.effective_total_rounds} 轮"
            f"（皇冠配额 {self.config.crown_rounds} 次，刷完皇冠停止={self.config.stop_after_crown}，"
            f"抓帧={self.capture.backend.value}，触控={self.touch.backend.value}）"
        )

        status = "completed"
        stop_reason = ""
        last_fsm: FSMResult | None = None
        target = self.config.effective_total_rounds

        try:
            for round_idx in range(1, target + 1):
                self.touch.check_stop()
                if (
                    self.config.stop_after_crown
                    and self.config.crown_rounds > 0
                    and (self.stats.crown_rounds_done >= self.config.crown_rounds or self.stats.crown_quota_exhausted)
                ):
                    stop_reason = f"已完成皇冠目标（{self.stats.crown_rounds_done}/{self.config.crown_rounds}）"
                    break

                r_t0 = self._clock()
                res = self.run_single_round(round_idx, log=emit)
                last_fsm = res
                r_elapsed = max(0.01, self._clock() - r_t0)

                if res.status == "completed":
                    if res.data.get("stopped_early"):
                        stop_reason = res.reason
                        break
                    self.stats.record_success(
                        r_elapsed,
                        borrowed_crown=bool(res.data.get("crown_borrowed")),
                        borrowed_support=bool(res.data.get("support_borrowed")),
                    )
                    emit(
                        f"第 {round_idx}/{target} 轮完成（本轮 {r_elapsed:.2f}s，"
                        f"均耗 {self.stats.avg_round_sec:.2f}s，"
                        f"皇冠 {self.stats.crown_rounds_done}/{self.config.crown_rounds}，"
                        f"预计日产 {self.stats.estimated_daily_rounds} 轮 / "
                        f"{self.stats.estimated_daily_fp} 友情点，"
                        f"较姬塔提速 {self.stats.speedup_vs_jita:.1f}x）",
                        data=self.stats.to_dict(),
                    )
                    continue

                if res.data.get("tp_exhausted") or self.stats.tp_exhausted:
                    status = "tp_exhausted"
                    stop_reason = res.reason
                    emit(stop_reason, level="warn", data=self.stats.to_dict())
                    break

                self.stats.record_failure()
                emit(
                    f"第 {round_idx} 轮未正常完成（{res.status}: {res.reason}），"
                    f"连续失败 {self.stats.consecutive_failures}/{self.config.max_consecutive_failures}",
                    level="warn",
                )
                if self.stats.consecutive_failures >= self.config.max_consecutive_failures:
                    status = "circuit_broken"
                    stop_reason = f"连续 {self.stats.consecutive_failures} 轮失败，已触发熔断安全停止"
                    emit(stop_reason, level="error", data=self.stats.to_dict())
                    break
        except StopRequested as exc:
            status = "stopped"
            stop_reason = str(exc)
            emit(stop_reason, level="warn", data=self.stats.to_dict())

        self.stats.elapsed_sec = max(0.0, self._clock() - run_started)
        summary = (
            f"刷友情点结束[{status}]：完成 {self.stats.completed_rounds}/{target} 轮，"
            f"皇冠 {self.stats.crown_rounds_done} 次，友情点 {self.stats.friend_point_rounds_done} 次，"
            f"均耗 {self.stats.avg_round_sec:.2f}s/轮，"
            f"预计日产 {self.stats.estimated_daily_rounds} 轮（{self.stats.estimated_daily_fp} 友情点）"
        )
        if stop_reason:
            summary = f"{summary} — {stop_reason}"

        return {
            "status": status,
            "reason": stop_reason or "已完成全部计划轮次",
            "summary": summary,
            "config": self.config.model_dump(mode="json"),
            "stats": self.stats.to_dict(),
            "capture_stats": self.capture.stats.to_dict(),
            "last_fsm": last_fsm.to_dict() if last_fsm else None,
        }
