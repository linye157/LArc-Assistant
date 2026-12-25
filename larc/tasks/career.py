"""Clean, modular v2 LArc Career Runner built on high-speed capture & pure strategies.

Replaces the 1,187-line legacy monolith with a focused, testable turn loop:
- Zero-OCR hot-path: energy bar pixel sampling (<0.2 ms), frame-diff transition detection,
  template page anchors, and pluggable training candidate scoring.
- Lazy cropped OCR ONLY when inspecting closing skill shop offers or uncataloged events.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Callable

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
from ..engine.detector import BarReader, Detector, compare_frames
from ..engine.input import FastInput


# Standard 720x1280 LArc career home ROIs (pixel-bar & button anchors)
ENERGY_BAR_ROI = (212, 118, 514, 138)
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


class FastCareerRunner:
    """High-speed LArc career evaluator and turn supervisor."""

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
        """Read energy percentage [0..100] from the top energy bar in ~0.15 ms (zero OCR)."""
        ratio = BarReader.read_horizontal_fill(frame, ENERGY_BAR_ROI, hsv_min=(12, 90, 120), hsv_max=(179, 255, 255))
        return max(0, min(100, int(round(ratio * 100))))

    def wait_transition_settled(
        self,
        before: np.ndarray,
        *,
        timeout: float = 4.0,
        poll_s: float = 0.04,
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
            diff_from_start = compare_frames(before, curr)
            if not diff_from_start.is_stable:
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
