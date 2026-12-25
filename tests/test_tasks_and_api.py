"""Integration tests for Daily/Limited tasks, FastCareerRunner, and FastAPI endpoints."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import cv2
from fastapi.testclient import TestClient
import numpy as np

from larc.core import (
    CareerConfig,
    GameCatalog,
    LocalWorkspaceStore,
    RaceCondition,
    RacePlan,
    SkillPolicy,
)
from larc.engine import CaptureBackend, Detector, FastInput, FrameCapture, InputBackend
from larc.server import AppRuntime, create_app
from larc.tasks import FastCareerRunner, LimitedEventRunner, RacerSelector
from larc.tasks.daily import DISTANCE_BADGE_ROIS, EventBannerScan, SURFACE_BADGE_ROIS


def _frame_with_aptitude(distance: str, dist_hsv: tuple[int, int, int], surf_hsv: tuple[int, int, int]) -> np.ndarray:
    frame = np.full((1280, 720, 3), 245, dtype=np.uint8)
    for roi, hsv in ((DISTANCE_BADGE_ROIS[distance], dist_hsv), (SURFACE_BADGE_ROIS["turf"], surf_hsv)):
        x1, y1, x2, y2 = roi
        patch = np.full((y2 - y1, x2 - x1, 3), hsv, dtype=np.uint8)
        frame[y1:y2, x1:x2] = cv2.cvtColor(patch, cv2.COLOR_HSV2BGR)
    return frame


class TestTasksAndAPI(unittest.TestCase):
    def test_racer_selector_skips_f_and_stops_on_s(self) -> None:
        # Initial screen -> after tap 0: G (gray) -> after tap 1: S (gold) + A turf (orange)
        frames = [
            np.full((1280, 720, 3), 245, dtype=np.uint8),
            _frame_with_aptitude("short", (0, 0, 147), (12, 170, 245)),
            _frame_with_aptitude("short", (21, 198, 227), (12, 170, 245)),
        ]
        idx = {"i": 0}
        taps: list[tuple[int, int]] = []

        def grab() -> np.ndarray:
            return frames[min(idx["i"], len(frames) - 1)]

        def sink(kind: str, args: tuple) -> None:
            if kind == "tap":
                taps.append(args)
                idx["i"] += 1

        cap = FrameCapture(backend=CaptureBackend.BITBLT, mock_provider=grab)
        touch = FastInput(backend=InputBackend.WIN32_MSG, mock_sink=sink)
        sel = RacerSelector(cap, touch, Detector())
        picked = sel.pick_aptitude_first(
            distance="short",
            surface="turf",
            min_distance_grade="A",
            grid_points=[(100, 600), (260, 600)],
        )
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.index, 1)
        self.assertEqual(picked.distance_grade, "S")

    def test_limited_event_runner_skips_completed_and_prevents_loop(self) -> None:
        frame = np.full((1280, 720, 3), 80, dtype=np.uint8)
        cap = FrameCapture(backend=CaptureBackend.BITBLT, mock_provider=lambda: frame)
        touch = FastInput(backend=InputBackend.WIN32_MSG, mock_sink=lambda *_: None)
        runner = LimitedEventRunner(cap, touch, Detector(), max_visits=2)

        res = runner.run_checked_visit(
            "限时传奇赛",
            ("传奇赛事",),
            banner_classifier=lambda _: EventBannerScan("completed", reason="活动已完成"),
        )
        self.assertEqual(res.status, "skipped")
        self.assertIn("已完成", res.reason)

        # Ambiguous / duplicate banners must also skip cleanly without clicking
        res2 = runner.run_checked_visit(
            "限时大赛",
            ("群英联赛",),
            banner_classifier=lambda _: EventBannerScan("ambiguous", reason="存在多个相似活动入口"),
        )
        self.assertEqual(res2.status, "skipped")
        self.assertEqual(touch.action_count, 0)

    def test_fast_career_runner_zero_ocr_inspect(self) -> None:
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        # Fill half of calibrated energy bar (230..510, 148..174)
        patch = np.full((26, 140, 3), (22, 210, 230), dtype=np.uint8)
        frame[148:174, 230:370] = cv2.cvtColor(patch, cv2.COLOR_HSV2BGR)

        cap = FrameCapture(backend=CaptureBackend.BITBLT, mock_provider=lambda: frame)
        touch = FastInput(backend=InputBackend.WIN32_MSG, mock_sink=lambda *_: None)
        det = Detector()
        cat = GameCatalog()
        plan = RacePlan(
            id="demo",
            title="凯旋门测试",
            character="北部玄驹",
            race=RaceCondition(id="kyoto-3200", name="天王奖春", course="京都", meters=3200, surface="turf"),
        )
        runner = FastCareerRunner(cap, touch, det, cat, plan, CareerConfig(plan_id="demo"))
        info = runner.inspect_live()
        self.assertAlmostEqual(info["energy_bar_pct"], 50, delta=3)
        self.assertIsNone(det._ocr_engine)  # Zero OCR loaded!

    def test_fastapi_endpoints_and_webui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalWorkspaceStore(root=Path(tmp))
            rt = AppRuntime(store=store)
            app = create_app(rt)
            client = TestClient(app)

            # WebUI served cleanly
            r_idx = client.get("/")
            self.assertEqual(r_idx.status_code, 200)
            self.assertIn("LArc v2", r_idx.text)

            r_health = client.get("/api/health")
            self.assertEqual(r_health.status_code, 200)
            self.assertFalse(r_health.json()["ocr_loaded"])

            # Catalog endpoints
            r_races = client.get("/api/catalog/races")
            self.assertGreater(len(r_races.json()["races"]), 0)
            r_skills = client.get("/api/catalog/skills", params={"style": "front", "only_eligible": "true"})
            self.assertGreater(r_skills.json()["total"], 0)

            # Plan CRUD + Jita preview + shop simulation
            plan = RacePlan(
                id="hanshin-1400-test",
                title="阪神1400 · 测试",
                character="真机伶",
                style="pace",
                race=RaceCondition(id="h1400", name="阪神1400", course="阪神", meters=1400, surface="turf", turn="顺·内"),
                skill_policy=SkillPolicy(core=["顺时针○"], extra=["短途齿轮"], deny=[]),
            )
            r_put = client.put(f"/api/plans/{plan.id}", json=plan.model_dump(mode="json"))
            self.assertEqual(r_put.status_code, 200)
            self.assertEqual(len(client.get("/api/plans").json()["plans"]), 1)

            r_jp = client.post(f"/api/plans/{plan.id}/jita-preview")
            self.assertEqual(r_jp.status_code, 200)
            self.assertEqual(r_jp.json()["enabled_count"], 2)

            r_sim = client.post(
                f"/api/plans/{plan.id}/simulate-shop",
                json={"available_sp": 500, "offers": [{"name": "顺时针○", "cost": 100}, {"name": "短途齿轮", "cost": 140}]},
            )
            self.assertEqual(r_sim.status_code, 200)
            self.assertEqual(r_sim.json()["total_cost"], 240)

            # Account Box + Daily Config
            r_acc = client.put("/api/account", json={"nickname": "我的测试号", "server": "简中服"})
            self.assertEqual(r_acc.status_code, 200)
            self.assertEqual(client.get("/api/account").json()["nickname"], "我的测试号")

            r_daily = client.put("/api/daily/config", json={"run_daily_legend": True, "legend_require_distance_grade": "S"})
            self.assertEqual(r_daily.status_code, 200)
            self.assertEqual(r_daily.json()["legend_require_distance_grade"], "S")


if __name__ == "__main__":
    unittest.main()
