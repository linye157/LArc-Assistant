"""Unit tests for the high-speed engine layer (capture, input, zero-OCR detector, anti-loop FSM)."""
from __future__ import annotations

import struct
import threading
import unittest

import cv2
import numpy as np

from larc.engine.capture import CaptureBackend, FrameCapture, decode_adb_raw
from larc.engine.detector import (
    AptitudeGrade,
    BarReader,
    Detector,
    compare_frames,
    dhash,
    hamming_distance,
)
from larc.engine.fsm import FSMResult, FSMState, StateMachine
from larc.engine.input import FastInput, InputBackend, StopRequested


def _make_hsv_patch(h: int, s: int, v: int, size: tuple[int, int] = (48, 48)) -> np.ndarray:
    hsv = np.full((size[1], size[0], 3), (h, s, v), dtype=np.uint8)
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


class TestEngineLayer(unittest.TestCase):
    def test_decode_adb_raw_rgba(self) -> None:
        w, h = 240, 420
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        rgba[:, :, 0] = 200  # R
        rgba[:, :, 1] = 100  # G
        rgba[:, :, 2] = 50   # B
        rgba[:, :, 3] = 255
        payload = struct.pack("<III", w, h, 1) + rgba.tobytes()
        bgr = decode_adb_raw(payload)
        self.assertEqual(bgr.shape, (h, w, 3))
        # RGBA -> BGR swaps R and B
        self.assertEqual(tuple(bgr[0, 0]), (50, 100, 200))

    def test_mock_capture_stats_and_jpeg(self) -> None:
        frame = np.full((1280, 720, 3), 90, dtype=np.uint8)
        with FrameCapture(backend=CaptureBackend.BITBLT, mock_provider=lambda: frame) as cap:
            out = cap.grab()
            self.assertEqual(out.shape, (1280, 720, 3))
            self.assertEqual(cap.stats.frames, 1)
            jpg = cap.encode_jpeg(out)
            self.assertTrue(jpg.startswith(b"\xff\xd8"))

    def test_fast_input_emergency_stop(self) -> None:
        events: list[tuple[str, tuple]] = []
        stop = threading.Event()
        touch = FastInput(
            backend=InputBackend.WIN32_MSG,
            stop_event=stop,
            mock_sink=lambda kind, args: events.append((kind, args)),
        )
        touch.tap(100, 200)
        touch.swipe(100, 200, 100, 500)
        self.assertEqual(len(events), 2)
        stop.set()
        with self.assertRaises(StopRequested):
            touch.tap(100, 200)

    def test_bar_reader_energy_and_filled_stars(self) -> None:
        canvas = np.zeros((100, 200, 3), dtype=np.uint8)
        # Fill 60% of horizontal bar with bright orange
        bar_bgr = _make_hsv_patch(20, 220, 230, size=(120, 20))
        canvas[10:30, 0:120] = bar_bgr
        ratio = BarReader.read_horizontal_fill(canvas, (0, 10, 200, 30))
        self.assertAlmostEqual(ratio, 0.6, delta=0.03)

        # Two filled gold stars + one hollow gray star -> must count exactly 2
        gold = _make_hsv_patch(24, 210, 235, size=(15, 15))
        gray = _make_hsv_patch(0, 10, 140, size=(15, 15))
        canvas[50:65, 10:25] = gold
        canvas[50:65, 40:55] = gold
        canvas[50:65, 70:85] = gray
        stars = BarReader.count_filled_stars(canvas, [(17, 57), (47, 57), (77, 57)])
        self.assertEqual(stars, 2)

    def test_zero_ocr_aptitude_classifier(self) -> None:
        # Calibrated against live Uma Musume CN v2.6.0 pixels (S=gold, A=orange, B=pink, C=green, D=blue, E=purple, G=gray)
        cases = [
            (AptitudeGrade.S, (21, 198, 227)),
            (AptitudeGrade.A, (12, 170, 245)),
            (AptitudeGrade.B, (171, 121, 245)),
            (AptitudeGrade.C, (53, 128, 215)),
            (AptitudeGrade.D, (105, 160, 210)),
            (AptitudeGrade.E, (143, 126, 227)),
            (AptitudeGrade.G, (0, 0, 147)),
        ]
        for expected, hsv in cases:
            frame = np.full((120, 120, 3), 255, dtype=np.uint8)
            frame[30:78, 30:78] = _make_hsv_patch(*hsv)
            detected = Detector.classify_aptitude(frame, (30, 30, 78, 78))
            self.assertEqual(detected, expected, msg=f"Failed grade {expected}")

    def test_template_match_and_frame_diff(self) -> None:
        det = Detector()
        rng = np.random.default_rng(42)
        frame = rng.integers(0, 255, size=(300, 300, 3), dtype=np.uint8)
        tpl = frame[80:120, 90:130].copy()
        res = det.match_template(frame, tpl)
        self.assertTrue(res.found)
        self.assertGreater(res.score, 0.99)
        self.assertEqual(res.center, (110, 100))

        self.assertTrue(compare_frames(frame, frame.copy()).is_stable)
        altered = frame.copy()
        altered[0:150, :] = 0
        self.assertFalse(compare_frames(frame, altered).is_stable)
        self.assertEqual(hamming_distance(dhash(frame), dhash(frame)), 0)
        # Ensure OCR was never loaded during all hot-path checks
        self.assertIsNone(det._ocr_engine)

    def test_fsm_anti_loop_visit_breaker_and_stall_breaker(self) -> None:
        # 1. Stall breaker: frame never changes -> breaks safely as "skipped"
        static_frame = np.full((160, 90, 3), 120, dtype=np.uint8)
        fsm_stall = StateMachine(
            "stall-test",
            [FSMState("loop_page", lambda f, c: True, lambda f, c: ("noop", None), max_visits=10)],
            max_steps=15,
            max_stalls=3,
            poll_interval=0.0,
        )
        res = fsm_stall.run(lambda: static_frame, sleep_fn=lambda _: None)
        self.assertEqual(res.status, "skipped")
        self.assertIn("无变化", res.reason)

        # 2. Visit breaker: frame changes each time but loops on the same state -> breaks at max_visits
        counter = {"n": 0}
        rng = np.random.default_rng(7)

        def changing_frame() -> np.ndarray:
            counter["n"] += 1
            return rng.integers(0, 255, size=(160, 90, 3), dtype=np.uint8)

        fsm_visit = StateMachine(
            "visit-test",
            [FSMState("event_list", lambda f, c: True, lambda f, c: ("tap", None), max_visits=3)],
            max_steps=20,
            max_stalls=10,
            poll_interval=0.0,
        )
        res2 = fsm_visit.run(changing_frame, sleep_fn=lambda _: None)
        self.assertEqual(res2.status, "skipped")
        self.assertIn("防死循环熔断", res2.reason)
        self.assertEqual(res2.steps, 4)


if __name__ == "__main__":
    unittest.main()
