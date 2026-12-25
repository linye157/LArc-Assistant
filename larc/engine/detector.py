"""Zero-OCR hot-path visual primitives built on vectorized NumPy & OpenCV.

Design goal: 95%+ of runtime checks (page routing, button readiness, energy/bond bars,
aptitude grades S-G, filled factor stars, screen stall detection) complete in 0.05-3 ms
with ZERO deep-learning OCR invocations.

RapidOCR is loaded *lazily* only when explicitly requested on small cropped ROIs
(e.g., closing skill shop names or uncataloged event titles) and cached by crop hash.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from hashlib import blake2b
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np


class AptitudeGrade(str, Enum):
    S = "S"
    A = "A"
    B = "B"
    C = "C"
    D = "D"
    E = "E"
    F = "F"
    G = "G"
    UNKNOWN = "?"

    @property
    def rank(self) -> int:
        order = {"S": 8, "A": 7, "B": 6, "C": 5, "D": 4, "E": 3, "F": 2, "G": 1, "?": 0}
        return order[self.value]


@dataclass(frozen=True)
class MatchResult:
    found: bool
    score: float
    center: tuple[int, int]
    box: tuple[int, int, int, int]


@dataclass(frozen=True)
class FrameDiff:
    mean_abs_diff: float
    changed_ratio: float
    hash_distance: int

    @property
    def is_stable(self) -> bool:
        return self.mean_abs_diff < 2.2 and self.hash_distance <= 2


def dhash(frame: np.ndarray, hash_size: int = 8) -> int:
    """64-bit difference hash for ultra-fast (<0.2 ms) screen fingerprinting & stall detection."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    resized = cv2.resize(gray, (hash_size + 1, hash_size), interpolation=cv2.INTER_AREA)
    diff = resized[:, 1:] > resized[:, :-1]
    bits = 0
    for val in diff.flatten():
        bits = (bits << 1) | int(val)
    return bits


def hamming_distance(h1: int, h2: int) -> int:
    return (h1 ^ h2).bit_count()


def compare_frames(prev: np.ndarray, curr: np.ndarray, roi: tuple[int, int, int, int] | None = None) -> FrameDiff:
    """Measure visual change between two frames in ~0.3 ms."""
    a = crop_roi(prev, roi) if roi else prev
    b = crop_roi(curr, roi) if roi else curr
    # Downsample to 180x320 for sub-millisecond diff
    small_a = cv2.resize(a, (180, 320), interpolation=cv2.INTER_AREA)
    small_b = cv2.resize(b, (180, 320), interpolation=cv2.INTER_AREA)
    delta = cv2.absdiff(small_a, small_b)
    mean_diff = float(delta.mean())
    changed = float((delta.max(axis=2) > 14).mean()) if delta.ndim == 3 else float((delta > 14).mean())
    dist = hamming_distance(dhash(small_a), dhash(small_b))
    return FrameDiff(round(mean_diff, 3), round(changed, 4), dist)


def crop_roi(frame: np.ndarray, roi: tuple[int, int, int, int]) -> np.ndarray:
    """Crop ``(x1, y1, x2, y2)`` safely clamped to frame bounds."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = roi
    x1 = max(0, min(w - 1, int(x1)))
    y1 = max(0, min(h - 1, int(y1)))
    x2 = max(x1 + 1, min(w, int(x2)))
    y2 = max(y1 + 1, min(h, int(y2)))
    return frame[y1:y2, x1:x2]


class BarReader:
    """Sub-millisecond pixel-row bar percentage reader (energy bar, bond gauges, progress bars)."""

    @staticmethod
    def read_horizontal_fill(
        frame: np.ndarray,
        roi: tuple[int, int, int, int],
        *,
        hsv_min: tuple[int, int, int] = (0, 60, 80),
        hsv_max: tuple[int, int, int] = (179, 255, 255),
    ) -> float:
        """Compute filled ratio [0.0, 1.0] along the horizontal axis of a bar ROI (<0.1 ms)."""
        patch = crop_roi(frame, roi)
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array(hsv_min, dtype=np.uint8), np.array(hsv_max, dtype=np.uint8))
        col_fill = (mask > 0).mean(axis=0)
        filled_cols = np.where(col_fill >= 0.45)[0]
        if len(filled_cols) == 0:
            return 0.0
        # Use rightmost contiguous filled pixel normalized to bar width
        return round(float((filled_cols[-1] + 1) / patch.shape[1]), 4)

    @staticmethod
    def count_filled_stars(
        frame: np.ndarray,
        star_centers: Iterable[tuple[int, int]],
        *,
        radius: int = 4,
        min_saturation: int = 85,
        min_value: int = 130,
    ) -> int:
        """Count filled factor stars directly by HSV saturation/value (never fooled by hollow stars!)."""
        hsv_frame = None
        count = 0
        h, w = frame.shape[:2]
        for cx, cy in star_centers:
            x1, y1 = max(0, cx - radius), max(0, cy - radius)
            x2, y2 = min(w, cx + radius + 1), min(h, cy + radius + 1)
            patch = frame[y1:y2, x1:x2]
            if patch.size == 0:
                continue
            hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
            sat = float(hsv[:, :, 1].mean())
            val = float(hsv[:, :, 2].mean())
            if sat >= min_saturation and val >= min_value:
                count += 1
        _ = hsv_frame
        return count


# Real-device calibrated HSV signatures measured on Uma Musume CN v2.6.0 (720x1280):
# S: gold (H~21), A: orange (H~12), B: pink-magenta (H~171), C: green (H~53),
# D: sky-blue (H~102), F: indigo-slate (H~124), E: purple (H~143), G: neutral gray (S~0, V~147).
_APTITUDE_HSV_RULES: list[tuple[AptitudeGrade, tuple[int, int, int], tuple[int, int, int]]] = [
    (AptitudeGrade.S, (18, 120, 160), (30, 255, 255)),     # Gold S (measured H_med=21)
    (AptitudeGrade.A, (7, 100, 160), (17, 255, 255)),      # Orange A (measured H_med=12)
    (AptitudeGrade.B, (162, 75, 160), (179, 255, 255)),    # Pink-magenta B (measured H_med=171)
    (AptitudeGrade.B, (0, 75, 160), (6, 255, 255)),        # Pink-red B wraparound
    (AptitudeGrade.C, (42, 70, 120), (75, 255, 255)),      # Green C (measured H_med=53)
    (AptitudeGrade.D, (88, 70, 120), (116, 255, 255)),     # Blue D
    (AptitudeGrade.F, (117, 45, 90), (133, 180, 220)),     # Indigo-slate F
    (AptitudeGrade.E, (134, 70, 120), (158, 255, 255)),    # Purple E (measured H_med=143)
    (AptitudeGrade.G, (0, 0, 70), (179, 38, 195)),         # Neutral gray G (measured S=0, V=147)
]


class Detector:
    """Fast template, pixel-probe, aptitude-grade, and lazy-OCR detector."""

    def __init__(self, template_dir: Path | None = None) -> None:
        self.template_dir = template_dir
        self._templates: dict[str, np.ndarray] = {}
        self._ocr_engine = None
        self._ocr_cache: dict[bytes, list[tuple[str, float, tuple[int, int]]]] = {}

    def load_template(self, name: str, path: Path | str | None = None) -> np.ndarray:
        if name in self._templates:
            return self._templates[name]
        file_path = Path(path) if path else (self.template_dir / f"{name}.png" if self.template_dir else Path(name))
        data = np.fromfile(str(file_path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            raise FileNotFoundError(f"Template not found or unreadable: {file_path}")
        self._templates[name] = img
        return img

    def register_template(self, name: str, image: np.ndarray) -> None:
        self._templates[name] = image

    def match_template(
        self,
        frame: np.ndarray,
        template: str | np.ndarray,
        *,
        roi: tuple[int, int, int, int] | None = None,
        threshold: float = 0.86,
        grayscale: bool = False,
    ) -> MatchResult:
        """OpenCV TM_CCOEFF_NORMED template match (typically 0.5-2.5 ms)."""
        tpl = self.load_template(template) if isinstance(template, str) else template
        ox, oy = (roi[0], roi[1]) if roi else (0, 0)
        haystack = crop_roi(frame, roi) if roi else frame
        if haystack.shape[0] < tpl.shape[0] or haystack.shape[1] < tpl.shape[1]:
            return MatchResult(False, 0.0, (0, 0), (0, 0, 0, 0))
        if grayscale:
            haystack = cv2.cvtColor(haystack, cv2.COLOR_BGR2GRAY) if haystack.ndim == 3 else haystack
            tpl = cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY) if tpl.ndim == 3 else tpl
        res = cv2.matchTemplate(haystack, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        th, tw = tpl.shape[:2]
        x1, y1 = ox + max_loc[0], oy + max_loc[1]
        x2, y2 = x1 + tw, y1 + th
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        return MatchResult(bool(max_val >= threshold), round(float(max_val), 4), (cx, cy), (x1, y1, x2, y2))

    def match_all_templates(
        self,
        frame: np.ndarray,
        template: str | np.ndarray,
        *,
        roi: tuple[int, int, int, int] | None = None,
        threshold: float = 0.86,
        min_distance: int = 20,
    ) -> list[MatchResult]:
        """Find all non-overlapping occurrences of a template in a single pass."""
        tpl = self.load_template(template) if isinstance(template, str) else template
        ox, oy = (roi[0], roi[1]) if roi else (0, 0)
        haystack = crop_roi(frame, roi) if roi else frame
        if haystack.shape[0] < tpl.shape[0] or haystack.shape[1] < tpl.shape[1]:
            return []
        res = cv2.matchTemplate(haystack, tpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= threshold)
        if len(xs) == 0:
            return []
        candidates = sorted(
            ((float(res[y, x]), int(x), int(y)) for x, y in zip(xs, ys)),
            reverse=True,
        )
        th, tw = tpl.shape[:2]
        picked: list[MatchResult] = []
        for score, x, y in candidates:
            cx, cy = ox + x + tw // 2, oy + y + th // 2
            if any(abs(cx - p.center[0]) < min_distance and abs(cy - p.center[1]) < min_distance for p in picked):
                continue
            picked.append(MatchResult(True, round(score, 4), (cx, cy), (ox + x, oy + y, ox + x + tw, oy + y + th)))
        return picked

    @staticmethod
    def probe_color(
        frame: np.ndarray,
        point: tuple[int, int],
        expected_bgr: tuple[int, int, int],
        *,
        tolerance: int = 18,
    ) -> bool:
        """Microsecond single-pixel BGR check for toggles, radio dots, and static anchors."""
        x, y = point
        pixel = frame[y, x].astype(np.int16)
        target = np.array(expected_bgr, dtype=np.int16)
        return bool(np.abs(pixel - target).max() <= tolerance)

    @staticmethod
    def classify_aptitude(frame: np.ndarray, roi: tuple[int, int, int, int]) -> AptitudeGrade:
        """Zero-OCR aptitude badge classifier (S/A/B/C/D/E/F/G) via color signature (<0.2 ms).

        Used in daily legend/race racer selection so distance aptitude S/A is always
        prioritized over raw rating without ever invoking OCR.
        """
        patch = crop_roi(frame, roi)
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        # Filter out near-white card background pixels
        fg_mask = (hsv[:, :, 1] > 45) | (hsv[:, :, 2] < 185)
        total = max(1, int(fg_mask.sum()))

        best_grade = AptitudeGrade.UNKNOWN
        best_ratio = 0.0
        for grade, lo, hi in _APTITUDE_HSV_RULES:
            mask = cv2.inRange(hsv, np.array(lo, dtype=np.uint8), np.array(hi, dtype=np.uint8))
            if grade != AptitudeGrade.G:
                mask = cv2.bitwise_and(mask, mask, mask=fg_mask.astype(np.uint8) * 255)
            ratio = float((mask > 0).sum()) / total
            if ratio > best_ratio:
                best_ratio = ratio
                best_grade = grade
        return best_grade if best_ratio >= 0.14 else AptitudeGrade.UNKNOWN

    def read_text_lazy(
        self,
        frame: np.ndarray,
        roi: tuple[int, int, int, int],
    ) -> list[tuple[str, float, tuple[int, int]]]:
        """Cold-path cropped OCR, strictly lazy-loaded and content-hash cached.

        Never called on hot-path turn loops; reserved for dynamic Chinese text like
        closing skill shop rows or uncataloged event titles.
        """
        patch = crop_roi(frame, roi)
        key = blake2b(patch.tobytes(), digest_size=12).digest()
        if key in self._ocr_cache:
            return self._ocr_cache[key]

        if self._ocr_engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._ocr_engine = RapidOCR()

        ox, oy = roi[0], roi[1]
        result, _ = self._ocr_engine(patch)
        hits: list[tuple[str, float, tuple[int, int]]] = []
        for row in result or ():
            box, text, conf = row
            cx = ox + int(sum(p[0] for p in box) / 4)
            cy = oy + int(sum(p[1] for p in box) / 4)
            hits.append((str(text).strip(), round(float(conf), 4), (cx, cy)))

        if len(self._ocr_cache) > 512:
            self._ocr_cache.clear()
        self._ocr_cache[key] = hits
        return hits


@lru_cache(maxsize=64)
def normalize_text(text: str) -> str:
    return "".join(ch for ch in text.strip() if not ch.isspace())
