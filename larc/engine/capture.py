"""High-speed zero-PNG framebuffer capture for LDPlayer 9 on Windows.

Primary paths read directly from the LDPlayer render surface into a pre-allocated
NumPy BGR buffer (~1-9 ms/frame, 60-400x faster than `adb exec-out screencap -p`):
- ``printwindow``: Win32 PrintWindow(PW_RENDERFULLCONTENT) — ~7-9 ms, works even when occluded.
- ``bitblt``: Win32 BitBlt — ~1-2 ms, fastest when window is visible.
- ``adb_raw``: Persistent fallback for minimized/headless instances.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
import os
from pathlib import Path
import shutil
import struct
import subprocess
import threading
import time
from typing import Callable

import cv2
import numpy as np


class CaptureBackend(str, Enum):
    PRINTWINDOW = "printwindow"
    BITBLT = "bitblt"
    ADB_RAW = "adb_raw"


@dataclass(frozen=True)
class EmulatorInstance:
    index: int
    title: str
    top_hwnd: int
    render_hwnd: int
    width: int
    height: int
    adb_serial: str | None = None

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "title": self.title,
            "top_hwnd": self.top_hwnd,
            "render_hwnd": self.render_hwnd,
            "width": self.width,
            "height": self.height,
            "adb_serial": self.adb_serial,
        }


@dataclass
class CaptureStats:
    backend: str
    frames: int = 0
    last_ms: float = 0.0
    avg_ms: float = 0.0
    min_ms: float = 0.0
    width: int = 0
    height: int = 0

    def record(self, elapsed_ms: float, width: int, height: int) -> None:
        self.frames += 1
        self.last_ms = round(elapsed_ms, 2)
        self.width = width
        self.height = height
        if self.frames == 1:
            self.avg_ms = self.last_ms
            self.min_ms = self.last_ms
        else:
            self.avg_ms = round(self.avg_ms * 0.85 + elapsed_ms * 0.15, 2)
            self.min_ms = round(min(self.min_ms, elapsed_ms), 2)

    def to_dict(self) -> dict:
        return {
            "backend": self.backend,
            "frames": self.frames,
            "last_ms": self.last_ms,
            "avg_ms": self.avg_ms,
            "min_ms": self.min_ms,
            "fps_cap": round(1000.0 / self.avg_ms, 1) if self.avg_ms > 0 else 0.0,
            "width": self.width,
            "height": self.height,
        }


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


_IS_WINDOWS = os.name == "nt"
if _IS_WINDOWS:
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    try:
        _user32.SetProcessDPIAware()
    except Exception:
        pass
    _gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    _gdi32.GetDIBits.restype = ctypes.c_int
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
else:
    _user32 = None
    _gdi32 = None
    _WNDENUMPROC = None


def resolve_adb_path(explicit: str | None = None) -> str | None:
    candidates = [
        explicit,
        os.getenv("LARC_ADB"),
        shutil.which("adb"),
        r"D:\leidian\LDPlayer9\adb.exe",
        r"C:\leidian\LDPlayer9\adb.exe",
        r"D:\LDPlayer\LDPlayer9\adb.exe",
        r"C:\LDPlayer\LDPlayer9\adb.exe",
    ]
    for item in candidates:
        if item and Path(item).is_file():
            return str(Path(item).resolve())
    return None


def list_adb_serials(adb_path: str | None = None) -> list[str]:
    exe = resolve_adb_path(adb_path)
    if not exe:
        return []
    try:
        proc = subprocess.run(
            [exe, "devices"],
            capture_output=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except OSError:
        return []
    serials: list[str] = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serials.append(parts[0])
    return serials


def discover_ldplayer_instances(adb_path: str | None = None) -> list[EmulatorInstance]:
    """Enumerate running LDPlayer 9 top windows and their exact RenderWindow child HWNDs."""
    if not _IS_WINDOWS:
        return []

    tops: list[tuple[int, str]] = []

    def _on_top(hwnd: int, _lp: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, cls, 256)
        length = _user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, title_buf, length + 1)
        if "LDPlayer" in cls.value or "雷电模拟器" in title_buf.value:
            tops.append((hwnd, title_buf.value))
        return True

    _user32.EnumWindows(_WNDENUMPROC(_on_top), 0)

    serials = [s for s in list_adb_serials(adb_path) if s.startswith("emulator-")]
    instances: list[EmulatorInstance] = []
    for idx, (top_hwnd, title) in enumerate(tops):
        render_hwnd = top_hwnd
        width, height = 0, 0

        def _on_child(chwnd: int, _lp: int) -> bool:
            nonlocal render_hwnd, width, height
            ccls = ctypes.create_unicode_buffer(256)
            _user32.GetClassNameW(chwnd, ccls, 256)
            ctitle = ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(chwnd, ctitle, 256)
            if ccls.value == "RenderWindow" or ctitle.value == "TheRender":
                rect = wintypes.RECT()
                _user32.GetClientRect(chwnd, ctypes.byref(rect))
                render_hwnd = chwnd
                width, height = rect.right, rect.bottom
                return False
            return True

        _user32.EnumChildWindows(top_hwnd, _WNDENUMPROC(_on_child), 0)
        if width <= 0 or height <= 0:
            rect = wintypes.RECT()
            _user32.GetClientRect(top_hwnd, ctypes.byref(rect))
            width, height = rect.right, rect.bottom

        serial = serials[idx] if idx < len(serials) else f"emulator-{5554 + idx * 2}"
        instances.append(
            EmulatorInstance(
                index=idx,
                title=title or f"LDPlayer-{idx}",
                top_hwnd=top_hwnd,
                render_hwnd=render_hwnd,
                width=width,
                height=height,
                adb_serial=serial,
            )
        )
    return instances


def decode_adb_raw(data: bytes) -> np.ndarray:
    """Decode Android `screencap` raw payload directly into a BGR NumPy array."""
    if len(data) < 12:
        raise ValueError("raw screencap header too short")
    width, height, fmt = struct.unpack_from("<III", data)
    bpp_map = {1: 4, 2: 4, 3: 3}
    if fmt not in bpp_map or not (240 <= width <= 4096) or not (240 <= height <= 4096):
        raise ValueError(f"unsupported raw screencap format: {width}x{height} fmt={fmt}")
    bpp = bpp_map[fmt]
    offset = len(data) - width * height * bpp
    if offset not in (12, 16):
        raise ValueError("raw screencap payload size mismatch")
    arr = np.frombuffer(data, dtype=np.uint8, offset=offset).reshape((height, width, bpp))
    if bpp == 4:
        return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


class FrameCapture:
    """Reusable high-speed frame grabber returning standard 720x1280 BGR NumPy arrays.

    Reuses GDI DC/HBITMAP and pre-allocated BGRA buffer across frames so each grab
    has near-zero allocation overhead (~1-9 ms).
    """

    def __init__(
        self,
        hwnd: int | None = None,
        *,
        backend: CaptureBackend = CaptureBackend.PRINTWINDOW,
        target_size: tuple[int, int] = (720, 1280),
        adb_path: str | None = None,
        adb_serial: str | None = None,
        mock_provider: Callable[[], np.ndarray] | None = None,
    ) -> None:
        self.hwnd = hwnd
        self.backend = backend
        self.target_size = target_size
        self.adb_path = resolve_adb_path(adb_path)
        self.adb_serial = adb_serial
        self._mock_provider = mock_provider
        self._lock = threading.Lock()
        self.stats = CaptureStats(backend=backend.value)

        # Reusable Win32 GDI resources
        self._dc_win = None
        self._dc_mem = None
        self._hbmp = None
        self._buf: np.ndarray | None = None
        self._bmi: _BITMAPINFOHEADER | None = None
        self._alloc_size: tuple[int, int] = (0, 0)

    def _release_gdi(self) -> None:
        if not _IS_WINDOWS:
            return
        if self._hbmp:
            _gdi32.DeleteObject(self._hbmp)
            self._hbmp = None
        if self._dc_mem:
            _gdi32.DeleteDC(self._dc_mem)
            self._dc_mem = None
        if self._dc_win and self.hwnd:
            _user32.ReleaseDC(self.hwnd, self._dc_win)
            self._dc_win = None
        self._alloc_size = (0, 0)
        self._buf = None
        self._bmi = None

    def _ensure_gdi(self, width: int, height: int) -> None:
        if self._alloc_size == (width, height) and self._buf is not None:
            return
        self._release_gdi()
        self._dc_win = _user32.GetDC(self.hwnd)
        self._dc_mem = _gdi32.CreateCompatibleDC(self._dc_win)
        self._hbmp = _gdi32.CreateCompatibleBitmap(self._dc_win, width, height)
        _gdi32.SelectObject(self._dc_mem, self._hbmp)
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = width
        bmi.biHeight = -height
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        self._bmi = bmi
        self._buf = np.empty((height, width, 4), dtype=np.uint8)
        self._alloc_size = (width, height)

    def _grab_win32(self) -> np.ndarray:
        if not _IS_WINDOWS or not self.hwnd:
            raise RuntimeError("Win32 capture requires a valid LDPlayer window handle")
        if _user32.IsIconic(self.hwnd):
            raise RuntimeError("Emulator window is minimized; switch to ADB fallback or restore window")
        rect = wintypes.RECT()
        _user32.GetClientRect(self.hwnd, ctypes.byref(rect))
        width, height = rect.right, rect.bottom
        if width <= 0 or height <= 0:
            raise RuntimeError(f"Invalid render window size: {width}x{height}")

        self._ensure_gdi(width, height)
        if self.backend == CaptureBackend.PRINTWINDOW:
            # PW_RENDERFULLCONTENT (2) captures DirectX/OpenGL surfaces even when occluded.
            ok = _user32.PrintWindow(self.hwnd, self._dc_mem, 2)
            if not ok:
                _gdi32.BitBlt(self._dc_mem, 0, 0, width, height, self._dc_win, 0, 0, 0x00CC0020)
        else:
            _gdi32.BitBlt(self._dc_mem, 0, 0, width, height, self._dc_win, 0, 0, 0x00CC0020)

        _gdi32.GetDIBits(
            self._dc_mem,
            self._hbmp,
            0,
            height,
            ctypes.c_void_p(self._buf.ctypes.data),
            ctypes.byref(self._bmi),
            0,
        )
        # Drop alpha channel -> contiguous BGR view/copy
        return np.ascontiguousarray(self._buf[:, :, :3])

    def _grab_adb_raw(self) -> np.ndarray:
        if not self.adb_path or not self.adb_serial:
            raise RuntimeError("ADB capture fallback requires adb_path and adb_serial")
        proc = subprocess.run(
            [self.adb_path, "-s", self.adb_serial, "exec-out", "screencap"],
            capture_output=True,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ADB screencap failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
        return decode_adb_raw(proc.stdout)

    def grab(self) -> np.ndarray:
        """Capture one frame as a BGR NumPy array normalized to ``target_size``."""
        with self._lock:
            t0 = time.perf_counter()
            if self._mock_provider is not None:
                frame = self._mock_provider()
            elif self.backend in (CaptureBackend.PRINTWINDOW, CaptureBackend.BITBLT):
                try:
                    frame = self._grab_win32()
                except RuntimeError:
                    if self.adb_path and self.adb_serial:
                        frame = self._grab_adb_raw()
                    else:
                        raise
            else:
                frame = self._grab_adb_raw()

            th, tw = self.target_size[1], self.target_size[0]
            if frame.shape[1] != tw or frame.shape[0] != th:
                frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA)

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.stats.record(elapsed_ms, frame.shape[1], frame.shape[0])
            return frame

    def encode_jpeg(self, frame: np.ndarray | None = None, *, quality: int = 75, max_width: int = 420) -> bytes:
        """Fast JPEG encoding for WebUI live preview stream."""
        img = frame if frame is not None else self.grab()
        if max_width and img.shape[1] > max_width:
            scale = max_width / img.shape[1]
            img = cv2.resize(img, (max_width, int(img.shape[0] * scale)), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            raise RuntimeError("Failed to encode preview JPEG")
        return encoded.tobytes()

    def close(self) -> None:
        with self._lock:
            self._release_gdi()

    def __enter__(self) -> "FrameCapture":
        return self

    def __exit__(self, *args) -> None:
        self.close()
