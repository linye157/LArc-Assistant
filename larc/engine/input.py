"""Low-latency background touch transport for LDPlayer 9.

Supports two zero-mouse-hijack transports:
- ``win32_msg``: Background WM_LBUTTONDOWN/MOUSEMOVE/LBUTTONUP directly to LDPlayer's
  RenderWindow child HWND (<1 ms, never moves the Windows cursor).
- ``adb_pipe``: Single persistent `adb -s <serial> shell` stdin pipe (no per-tap
  process creation overhead, works even when minimized).
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from enum import Enum
import os
import subprocess
import threading
import time
from typing import Callable

from .capture import resolve_adb_path


class InputBackend(str, Enum):
    WIN32_MSG = "win32_msg"
    ADB_PIPE = "adb_pipe"


_IS_WINDOWS = os.name == "nt"
if _IS_WINDOWS:
    _user32 = ctypes.windll.user32
else:
    _user32 = None

_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_MOUSEMOVE = 0x0200
_MK_LBUTTON = 0x0001
_VK_F8 = 0x77


def _lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


class StopRequested(RuntimeError):
    """Raised immediately when F8 or API emergency stop is triggered."""


class FastInput:
    """Low-latency background touch sender with built-in emergency stop guard."""

    def __init__(
        self,
        *,
        hwnd: int | None = None,
        backend: InputBackend = InputBackend.WIN32_MSG,
        source_size: tuple[int, int] = (720, 1280),
        adb_path: str | None = None,
        adb_serial: str | None = None,
        stop_event: threading.Event | None = None,
        mock_sink: Callable[[str, tuple], None] | None = None,
    ) -> None:
        self.hwnd = hwnd
        self.backend = backend
        self.source_size = source_size
        self.adb_path = resolve_adb_path(adb_path)
        self.adb_serial = adb_serial
        self.stop_event = stop_event or threading.Event()
        self._mock_sink = mock_sink
        self._lock = threading.Lock()
        self._shell_proc: subprocess.Popen | None = None
        self.last_latency_ms: float = 0.0
        self.action_count: int = 0

    def is_stopped(self) -> bool:
        if self.stop_event.is_set():
            return True
        if _IS_WINDOWS and (_user32.GetAsyncKeyState(_VK_F8) & 0x8000):
            self.stop_event.set()
            return True
        return False

    def check_stop(self) -> None:
        if self.is_stopped():
            raise StopRequested("已触发急停（F8 或界面停止）")

    def sleep(self, seconds: float) -> None:
        end = time.perf_counter() + max(0.0, seconds)
        while time.perf_counter() < end:
            self.check_stop()
            time.sleep(min(0.02, max(0.0, end - time.perf_counter())))

    def _scale_to_hwnd(self, x: int, y: int) -> tuple[int, int]:
        if not _IS_WINDOWS or not self.hwnd:
            return x, y
        rect = wintypes.RECT()
        _user32.GetClientRect(self.hwnd, ctypes.byref(rect))
        cw, ch = rect.right, rect.bottom
        if cw <= 0 or ch <= 0:
            return x, y
        sx = int(round(x * cw / self.source_size[0]))
        sy = int(round(y * ch / self.source_size[1]))
        return max(0, min(cw - 1, sx)), max(0, min(ch - 1, sy))

    def _ensure_adb_pipe(self) -> subprocess.Popen:
        if self._shell_proc and self._shell_proc.poll() is None:
            return self._shell_proc
        if not self.adb_path or not self.adb_serial:
            raise RuntimeError("ADB pipe requires adb_path and adb_serial")
        self._shell_proc = subprocess.Popen(
            [self.adb_path, "-s", self.adb_serial, "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return self._shell_proc

    def _send_adb_cmd(self, cmd: str) -> None:
        proc = self._ensure_adb_pipe()
        assert proc.stdin is not None
        proc.stdin.write((cmd + "\n").encode("utf-8"))
        proc.stdin.flush()

    def tap(self, x: int, y: int, *, hold_ms: int = 25) -> None:
        self.check_stop()
        t0 = time.perf_counter()
        with self._lock:
            if self._mock_sink is not None:
                self._mock_sink("tap", (x, y))
            elif self.backend == InputBackend.WIN32_MSG and _IS_WINDOWS and self.hwnd:
                wx, wy = self._scale_to_hwnd(x, y)
                lp = _lparam(wx, wy)
                _user32.PostMessageW(self.hwnd, _WM_LBUTTONDOWN, _MK_LBUTTON, lp)
                if hold_ms > 0:
                    time.sleep(hold_ms / 1000.0)
                _user32.PostMessageW(self.hwnd, _WM_LBUTTONUP, 0, lp)
            else:
                self._send_adb_cmd(f"input tap {int(x)} {int(y)}")
            self.action_count += 1
            self.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration_ms: int = 280, steps: int = 12) -> None:
        self.check_stop()
        t0 = time.perf_counter()
        with self._lock:
            if self._mock_sink is not None:
                self._mock_sink("swipe", (x1, y1, x2, y2, duration_ms))
            elif self.backend == InputBackend.WIN32_MSG and _IS_WINDOWS and self.hwnd:
                sx1, sy1 = self._scale_to_hwnd(x1, y1)
                sx2, sy2 = self._scale_to_hwnd(x2, y2)
                _user32.PostMessageW(self.hwnd, _WM_LBUTTONDOWN, _MK_LBUTTON, _lparam(sx1, sy1))
                step_dt = max(0.005, (duration_ms / 1000.0) / max(1, steps))
                for i in range(1, steps + 1):
                    self.check_stop()
                    ix = int(round(sx1 + (sx2 - sx1) * i / steps))
                    iy = int(round(sy1 + (sy2 - sy1) * i / steps))
                    _user32.PostMessageW(self.hwnd, _WM_MOUSEMOVE, _MK_LBUTTON, _lparam(ix, iy))
                    time.sleep(step_dt)
                _user32.PostMessageW(self.hwnd, _WM_LBUTTONUP, 0, _lparam(sx2, sy2))
            else:
                self._send_adb_cmd(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(duration_ms)}")
            self.action_count += 1
            self.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    def close(self) -> None:
        with self._lock:
            if self._shell_proc is not None:
                try:
                    self._shell_proc.terminate()
                except OSError:
                    pass
                self._shell_proc = None

    def __enter__(self) -> "FastInput":
        return self

    def __exit__(self, *args) -> None:
        self.close()
