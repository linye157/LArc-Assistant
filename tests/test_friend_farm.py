"""Unit tests for the high-speed Crown + Friend Point farming runner."""
from __future__ import annotations

import threading
import unittest

import numpy as np

from larc.engine import CaptureBackend, Detector, FastInput, FrameCapture, InputBackend
from larc.tasks.friend_farm import (
    DEFAULT_FARM_COORDS,
    FRIEND_POINTS_PER_BORROW,
    JITA_BASELINE_ROUND_SEC,
    FriendFarmConfig,
    FriendFarmRunner,
)


def _page_frame(page_id: int) -> np.ndarray:
    """Create a distinct synthetic 720x1280 frame with a unique perceptual dHash."""
    rng = np.random.default_rng(seed=1000 + page_id * 97)
    small = rng.integers(0, 255, size=(16, 9, 3), dtype=np.uint8)
    return np.repeat(np.repeat(small, 80, axis=0), 80, axis=1)


class _SimClock:
    """Deterministic virtual clock for testing speed & daily yield metrics."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, sec: float) -> None:
        self.now += sec


class _SimulatedUmaGame:
    """Live-calibrated CN Ver.2.6.0-11380 state-transition simulator."""

    PAGE_IDS = {
        "home": 1,
        "scenario_select": 2,
        "career_mode_modal": 3,
        "trainee_select": 4,
        "parent_select": 5,
        "borrow_parent_list": 6,
        "borrow_parent_confirm": 7,
        "support_select": 8,
        "borrow_support_list": 9,
        "career_confirm": 10,
        "shorten_event_modal": 11,
        "intro_cutscene": 12,
        "career_main": 13,
        "career_menu_modal": 14,
        "give_up_confirm": 15,
        "tp_insufficient": 16,
    }

    def __init__(
        self,
        clock: _SimClock,
        *,
        daily_crown_quota: int = 15,
        tp_rounds_available: int = 999,
        intro_taps_needed: int = 2,
        show_career_mode_modal: bool = True,
        stall_forever_on: str | None = None,
    ) -> None:
        self.clock = clock
        self.daily_crown_quota = daily_crown_quota
        self.tp_rounds_available = tp_rounds_available
        self.intro_taps_needed = intro_taps_needed
        self.show_career_mode_modal = show_career_mode_modal
        self.stall_forever_on = stall_forever_on

        self.page = "home"
        self.intro_taps = 0
        self.frame_nonce = 0
        self.taps: list[tuple[int, int]] = []
        self.crown_borrows_used = 0
        self.support_borrows_used = 0
        self.rounds_started = 0
        self.rental_exhausted_visible = False
        self.rental_tab_active = False

    def grab(self) -> np.ndarray:
        self.clock.advance(0.015)  # ~15ms PrintWindow capture
        if self.page == self.stall_forever_on:
            return _page_frame(999)
        if self.page == "intro_cutscene":
            return _page_frame(100 + self.intro_taps)
        return _page_frame(self.PAGE_IDS[self.page] + self.frame_nonce * 20)

    def classify(self, _frame: np.ndarray, _ctx: dict) -> str:
        return self.page

    def on_input(self, kind: str, args: tuple) -> None:
        if kind != "tap":
            return
        pt = (int(args[0]), int(args[1]))
        self.taps.append(pt)
        self.clock.advance(0.07)  # 70ms Win32 tap

        if self.page == self.stall_forever_on:
            return

        if self.page == "home" and pt == DEFAULT_FARM_COORDS["home_career"]:
            self.page = "scenario_select"
            self.clock.advance(1.2)
        elif self.page == "scenario_select" and pt == DEFAULT_FARM_COORDS["next_btn"]:
            self.page = "career_mode_modal" if self.show_career_mode_modal else "trainee_select"
            self.clock.advance(0.9)
        elif self.page == "career_mode_modal":
            if pt == DEFAULT_FARM_COORDS["career_mode_ok"]:
                self.page = "trainee_select"
                self.clock.advance(0.9)
        elif self.page == "trainee_select" and pt == DEFAULT_FARM_COORDS["next_btn"]:
            self.page = "parent_select"
            self.clock.advance(1.0)
        elif self.page == "parent_select":
            if pt == DEFAULT_FARM_COORDS["borrow_parent_slot"]:
                self.page = "borrow_parent_list"
                self.rental_tab_active = False
                self.rental_exhausted_visible = self.crown_borrows_used >= self.daily_crown_quota
                self.clock.advance(0.8)
            elif pt == DEFAULT_FARM_COORDS["next_btn"]:
                self.page = "support_select"
                self.clock.advance(1.0)
        elif self.page == "borrow_parent_list":
            if pt == DEFAULT_FARM_COORDS["rental_parent_tab"]:
                self.rental_tab_active = True
                self.frame_nonce += 1
                self.clock.advance(0.5)
            elif pt == DEFAULT_FARM_COORDS["rental_first_item"] and self.rental_tab_active:
                self.frame_nonce += 1
                self.clock.advance(0.4)
            elif pt == DEFAULT_FARM_COORDS["own_parent_tab"]:
                self.rental_tab_active = False
                self.frame_nonce += 1
            elif pt == DEFAULT_FARM_COORDS["own_first_item"]:
                self.frame_nonce += 1
            elif pt == DEFAULT_FARM_COORDS["modal_ok"]:
                if self.rental_tab_active:
                    self.page = "borrow_parent_confirm"
                else:
                    self.page = "parent_select"
                self.clock.advance(0.7)
        elif self.page == "borrow_parent_confirm" and pt == DEFAULT_FARM_COORDS["borrow_parent_ok"]:
            self.crown_borrows_used += 1
            self.page = "parent_select"
            self.clock.advance(0.8)
        elif self.page == "support_select":
            if pt == DEFAULT_FARM_COORDS["borrow_support_slot"]:
                self.page = "borrow_support_list"
                self.clock.advance(1.0)
            elif pt == DEFAULT_FARM_COORDS["start_career_btn"]:
                if self.rounds_started >= self.tp_rounds_available:
                    self.page = "tp_insufficient"
                else:
                    self.page = "career_confirm"
                self.clock.advance(0.8)
        elif self.page == "borrow_support_list" and pt == DEFAULT_FARM_COORDS["support_first_item"]:
            self.support_borrows_used += 1
            self.page = "support_select"
            self.clock.advance(0.8)
        elif self.page == "career_confirm" and pt == DEFAULT_FARM_COORDS["confirm_start_btn"]:
            self.rounds_started += 1
            self.intro_taps = 0
            self.page = "shorten_event_modal" if self.rounds_started == 1 else "intro_cutscene"
            self.clock.advance(3.2)
        elif self.page == "shorten_event_modal" and pt == DEFAULT_FARM_COORDS["shorten_event_ok"]:
            self.page = "intro_cutscene"
            self.clock.advance(1.0)
        elif self.page == "intro_cutscene" and pt == DEFAULT_FARM_COORDS["intro_skip_btn"]:
            self.intro_taps += 1
            self.clock.advance(0.7)
            if self.intro_taps >= self.intro_taps_needed:
                self.page = "career_main"
                self.clock.advance(2.0)
        elif self.page == "career_main" and pt == DEFAULT_FARM_COORDS["career_menu_btn"]:
            self.page = "career_menu_modal"
            self.clock.advance(0.6)
        elif self.page == "career_menu_modal" and pt == DEFAULT_FARM_COORDS["menu_give_up_btn"]:
            self.page = "give_up_confirm"
            self.clock.advance(0.6)
        elif self.page == "give_up_confirm" and pt == DEFAULT_FARM_COORDS["give_up_confirm_btn"]:
            # Calibrated CN behavior: confirming give-up returns directly to Home
            self.page = "home"
            self.clock.advance(2.5)
        elif self.page == "tp_insufficient" and pt == DEFAULT_FARM_COORDS["tp_cancel_btn"]:
            self.page = "support_select"


def _make_fast_input(sim: _SimulatedUmaGame, stop_event: threading.Event | None = None) -> FastInput:
    touch = FastInput(backend=InputBackend.WIN32_MSG, stop_event=stop_event, mock_sink=sim.on_input)

    def _virtual_sleep(sec: float) -> None:
        touch.check_stop()
        sim.clock.advance(max(0.0, sec))

    touch.sleep = _virtual_sleep  # type: ignore[method-assign]
    return touch


class TestFriendFarmRunner(unittest.TestCase):
    def test_crown_then_friend_point_seamless_switch_and_stats(self) -> None:
        clock = _SimClock()
        sim = _SimulatedUmaGame(clock, daily_crown_quota=15)
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=sim.grab)
        touch = _make_fast_input(sim)
        det = Detector()

        cfg = FriendFarmConfig(
            total_rounds=5,
            crown_rounds=2,
            stop_after_crown=False,
            borrow_support_every_round=True,
            poll_interval_s=0.05,
        )
        runner = FriendFarmRunner(cap, touch, det, cfg, page_classifier=sim.classify, clock=clock)
        runner.is_rental_exhausted = lambda _f: sim.rental_exhausted_visible  # type: ignore[method-assign]

        result = runner.run()

        self.assertEqual(result["status"], "completed")
        stats = result["stats"]
        self.assertEqual(stats["completed_rounds"], 5)
        self.assertEqual(stats["crown_rounds_done"], 2)
        self.assertEqual(stats["friend_point_rounds_done"], 5)
        self.assertEqual(sim.crown_borrows_used, 2)
        self.assertEqual(sim.support_borrows_used, 5)
        self.assertGreater(stats["avg_round_sec"], 0.0)
        self.assertLess(stats["avg_round_sec"], 40.0)
        self.assertEqual(stats["estimated_daily_rounds"], int(round(86400.0 / stats["avg_round_sec"])))
        self.assertEqual(stats["estimated_daily_fp"], stats["estimated_daily_rounds"] * FRIEND_POINTS_PER_BORROW)
        self.assertAlmostEqual(stats["speedup_vs_jita"], round(JITA_BASELINE_ROUND_SEC / stats["avg_round_sec"], 2))
        self.assertGreater(stats["speedup_vs_jita"], 4.0)
        self.assertIsNone(det._ocr_engine)

    def test_stop_after_crown_honors_crown_cap(self) -> None:
        clock = _SimClock()
        sim = _SimulatedUmaGame(clock, daily_crown_quota=15)
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=sim.grab)
        touch = _make_fast_input(sim)
        cfg = FriendFarmConfig(total_rounds=50, crown_rounds=3, stop_after_crown=True)
        self.assertEqual(cfg.effective_total_rounds, 3)

        runner = FriendFarmRunner(cap, touch, Detector(), cfg, page_classifier=sim.classify, clock=clock)
        runner.is_rental_exhausted = lambda _f: False  # type: ignore[method-assign]
        res = runner.run()

        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["stats"]["completed_rounds"], 3)
        self.assertEqual(res["stats"]["crown_rounds_done"], 3)

    def test_daily_crown_quota_exhaustion_gracefully_continues_fp_farming(self) -> None:
        clock = _SimClock()
        sim = _SimulatedUmaGame(clock, daily_crown_quota=1)
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=sim.grab)
        touch = _make_fast_input(sim)
        cfg = FriendFarmConfig(total_rounds=3, crown_rounds=10, stop_after_crown=False)

        runner = FriendFarmRunner(cap, touch, Detector(), cfg, page_classifier=sim.classify, clock=clock)
        runner.is_rental_exhausted = lambda _f: sim.rental_exhausted_visible  # type: ignore[method-assign]
        res = runner.run()

        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["stats"]["crown_quota_exhausted"])
        self.assertEqual(res["stats"]["crown_rounds_done"], 1)
        self.assertEqual(res["stats"]["completed_rounds"], 3)
        self.assertEqual(res["stats"]["friend_point_rounds_done"], 3)

    def test_tp_insufficient_stops_safely_without_spending_jewels(self) -> None:
        clock = _SimClock()
        sim = _SimulatedUmaGame(clock, tp_rounds_available=1)
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=sim.grab)
        touch = _make_fast_input(sim)
        cfg = FriendFarmConfig(total_rounds=5, crown_rounds=1, tp_restore_mode="stop")

        runner = FriendFarmRunner(cap, touch, Detector(), cfg, page_classifier=sim.classify, clock=clock)
        runner.is_rental_exhausted = lambda _f: False  # type: ignore[method-assign]
        res = runner.run()

        self.assertEqual(res["status"], "tp_exhausted")
        self.assertTrue(res["stats"]["tp_exhausted"])
        self.assertEqual(res["stats"]["completed_rounds"], 1)
        self.assertIn(DEFAULT_FARM_COORDS["tp_cancel_btn"], sim.taps)

    def test_fsm_stall_circuit_breaker_prevents_infinite_loop(self) -> None:
        clock = _SimClock()
        sim = _SimulatedUmaGame(clock, stall_forever_on="scenario_select")
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=sim.grab)
        touch = _make_fast_input(sim)
        cfg = FriendFarmConfig(
            total_rounds=5,
            crown_rounds=0,
            max_stalls_per_round=2,
            max_consecutive_failures=2,
            transition_timeout_s=0.5,
        )

        runner = FriendFarmRunner(cap, touch, Detector(), cfg, page_classifier=sim.classify, clock=clock)
        res = runner.run()

        self.assertEqual(res["status"], "circuit_broken")
        self.assertEqual(res["stats"]["completed_rounds"], 0)
        self.assertEqual(res["stats"]["failed_rounds"], 2)
        self.assertIn("熔断", res["reason"])

    def test_emergency_stop_halts_immediately(self) -> None:
        clock = _SimClock()
        sim = _SimulatedUmaGame(clock)
        stop_ev = threading.Event()
        stop_ev.set()
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=sim.grab)
        touch = _make_fast_input(sim, stop_event=stop_ev)
        cfg = FriendFarmConfig(total_rounds=10, crown_rounds=2)

        runner = FriendFarmRunner(cap, touch, Detector(), cfg, page_classifier=sim.classify, clock=clock)
        res = runner.run()

        self.assertEqual(res["status"], "stopped")
        self.assertEqual(res["stats"]["completed_rounds"], 0)
        self.assertEqual(len(sim.taps), 0)

    def test_custom_coord_override(self) -> None:
        cfg = FriendFarmConfig(coords={"home_career": (500, 1000)})
        self.assertEqual(cfg.coord("home_career"), (500, 1000))
        self.assertEqual(cfg.coord("next_btn"), DEFAULT_FARM_COORDS["next_btn"])

    def test_find_friend_by_name_scrolls_and_matches(self) -> None:
        clock = _SimClock()
        frames = [_page_frame(50), _page_frame(51)]
        state = {"page_idx": 0, "swipes": 0}

        def grab() -> np.ndarray:
            return frames[state["page_idx"]]

        def sink(kind: str, _args: tuple) -> None:
            if kind == "swipe":
                state["swipes"] += 1
                state["page_idx"] = 1

        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=grab)
        touch = FastInput(backend=InputBackend.WIN32_MSG, mock_sink=sink)
        touch.sleep = lambda sec: clock.advance(sec)  # type: ignore[method-assign]
        det = Detector()

        def fake_ocr(frame: np.ndarray, _roi: tuple[int, int, int, int]):
            if np.array_equal(frame, frames[0]):
                return [("路人好友A", 0.95, (320, 420))]
            return [("我的大号", 0.98, (320, 580))]

        det.read_text_lazy = fake_ocr  # type: ignore[method-assign]
        cfg = FriendFarmConfig(target_friend_name="我的大号", fast_select_first_friend=False)
        runner = FriendFarmRunner(cap, touch, det, cfg, clock=clock)

        pt = runner.find_friend_in_list(frames[0], list_kind="support")
        self.assertEqual(pt, (320, 580))
        self.assertEqual(state["swipes"], 1)

    def test_tp_bottle_only_refuses_jewel_only_modal(self) -> None:
        clock = _SimClock()
        sim = _SimulatedUmaGame(clock, tp_rounds_available=0)
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=sim.grab)
        touch = _make_fast_input(sim)
        det = Detector()
        det.read_text_lazy = lambda _f, _roi: [("训练值不足", 0.99, (360, 320)), ("使用10宝石恢复", 0.99, (360, 520))]  # type: ignore[method-assign]

        cfg = FriendFarmConfig(total_rounds=2, crown_rounds=0, tp_restore_mode="bottle_only")
        runner = FriendFarmRunner(cap, touch, det, cfg, page_classifier=sim.classify, clock=clock)
        res = runner.run()

        self.assertEqual(res["status"], "tp_exhausted")
        self.assertIn(DEFAULT_FARM_COORDS["tp_cancel_btn"], sim.taps)
        self.assertNotIn(DEFAULT_FARM_COORDS["tp_bottle_use_btn"], sim.taps)

    def test_default_classify_page_recognizes_live_cn_screens(self) -> None:
        frame = _page_frame(7)
        cap = FrameCapture(backend=CaptureBackend.PRINTWINDOW, mock_provider=lambda: frame)
        touch = FastInput(backend=InputBackend.WIN32_MSG, mock_sink=lambda *_: None)
        det = Detector()
        runner = FriendFarmRunner(cap, touch, det, FriendFarmConfig())

        cases = [
            ({"modal": [("训练值不足", 0.99, (360, 400))]}, {}, "tp_insufficient"),
            ({"modal": [("即将放弃养成", 0.99, (360, 586)), ("当前数据会被删除", 0.99, (338, 734))]}, {}, "give_up_confirm"),
            ({"modal": [("菜单", 0.99, (360, 329)), ("保存并退出", 0.99, (230, 558)), ("放弃", 0.99, (557, 559))]}, {}, "career_menu_modal"),
            ({"modal": [("选择养成模式", 0.99, (360, 330)), ("普通模式", 0.99, (267, 440))]}, {}, "career_mode_modal"),
            ({"modal": [("今日剩余借用次数", 0.99, (237, 682)), ("取消", 0.99, (201, 835)), ("确定", 0.99, (518, 835))]}, {}, "borrow_parent_confirm"),
            ({"modal": [("缩短事件设置", 0.99, (360, 330)), ("确定", 0.99, (360, 919))]}, {}, "shorten_event_modal"),
            ({"header": [("最终确认", 0.99, (360, 65))], "bottom": [("消耗15训练值开始养成", 0.99, (356, 1061)), ("开始养成！", 0.99, (511, 1182))]}, {}, "career_confirm"),
            ({"header": [("选择剧本", 0.99, (65, 177))]}, {}, "scenario_select"),
            ({"header": [("选择养成优俊少女", 0.99, (104, 177))]}, {}, "trainee_select"),
            ({"header": [("选择继承优俊少女", 0.99, (104, 177))], "drawer": [("第1人", 0.99, (74, 666))]}, {}, "parent_select"),
            ({"header": [("选择继承优俊少女", 0.99, (104, 177))], "drawer": [("优俊少女名人堂", 0.99, (190, 658)), ("出借", 0.99, (530, 657))]}, {}, "borrow_parent_list"),
            ({"header": [("协助卡编成", 0.99, (76, 177))]}, {}, "support_select"),
            ({"header": [("选择好友协助卡", 0.99, (360, 65))]}, {}, "borrow_support_list"),
            ({"header": [("养成", 0.99, (48, 22)), ("初级出道前", 0.99, (218, 54)), ("回合", 0.99, (119, 105))]}, {}, "career_main"),
            ({"bottom": [("养成", 0.99, (544, 1100)), ("强化编成", 0.99, (75, 1249)), ("主页", 0.99, (360, 1251))]}, {}, "home"),
        ]
        for roi_map, ctx, expected in cases:
            runner._read_roi_texts = lambda _f, name, m=roi_map: m.get(name, [])  # type: ignore[method-assign]
            self.assertEqual(runner.classify_page(frame, ctx), expected)


if __name__ == "__main__":
    unittest.main()
