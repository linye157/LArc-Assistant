"""ADB transport for the Android guest; independent of host input and window placement."""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
from io import BytesIO
from pathlib import Path

from PIL import Image

from .vision import ReadError


def resolve_adb(explicit=None):
    for value in (explicit, os.getenv("LARC_ADB"),
                  Path(os.environ["ANDROID_SDK_ROOT"]) / "platform-tools" / "adb.exe"
                  if os.getenv("ANDROID_SDK_ROOT") else None,
                  shutil.which("adb")):
        if value:
            path = Path(value).expanduser()
            if path.is_file():
                return str(path.resolve())
            if value == explicit:
                raise ReadError(f"找不到 ADB：{path}")
    for drive in ('C:', 'D:'):
        for folder in ('leidian', 'Program Files', 'LDPlayer'):
            path = Path(f"{drive}/{folder}/LDPlayer9/adb.exe")
            if path.is_file():
                return str(path.resolve())
    raise ReadError("找不到 adb.exe。可在助手中选雷电安装目录里的 adb.exe，或设置 LARC_ADB。")


def _call(executable, args, timeout=8):
    try:
        result = subprocess.run([executable, *args], capture_output=True, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"ADB 命令未完成：{exc}") from exc
    if result.returncode:
        reason = (result.stderr or result.stdout).decode('utf-8', 'replace').strip()
        raise ReadError(f"ADB 操作失败：{reason or result.returncode}")
    return result.stdout


def devices(executable):
    rows = _call(executable, ['devices', '-l']).decode('utf-8', 'replace').splitlines()
    states = {"device", "offline", "unauthorized", "recovery", "bootloader", "sideload", "authorizing"}
    return {parts[0]: parts[1] for row in rows if len(parts := row.split()) >= 2 and parts[1] in states}


def decode_raw_frame(data):
    """Read the legacy and dataspace screencap layouts, without guessing the stride."""
    if len(data) < 12:
        raise ValueError("incomplete screencap header")
    width, height, fmt = struct.unpack_from('<III', data)
    formats = {1: ('RGBX', 4), 2: ('RGBX', 4), 3: ('RGB', 3)}
    if fmt not in formats or not 240 <= width <= 4096 or not 1.72 < height / width < 1.83:
        raise ValueError("unsupported raw screencap format or dimensions")
    mode, bpp = formats[fmt]
    offset = len(data) - width * height * bpp
    # Older Android versions have three u32 header fields; newer versions add one.
    if offset not in {12, 16}:
        raise ValueError("raw screencap payload length mismatch")
    return Image.frombytes('RGB', (width, height), data[offset:], 'raw', mode)


class AndroidWindow:
    """Runner-compatible device transports. All coordinates are Android screenshot pixels."""

    settle = .24

    def __init__(self, executable, serial=None, *, size=None, capture_format="png"):
        self.executable = resolve_adb(executable)
        available = devices(self.executable)
        if not serial:
            # A phone connected over USB is not a default target for a game run.
            emulators = [name for name, status in available.items()
                         if name.startswith('emulator-') and status == 'device']
            if len(emulators) != 1:
                raise ReadError("请明确选择一个在线雷电实例。当前 ADB 设备：" + str(available))
            serial = emulators[0]
        if available.get(serial) != 'device':
            raise ReadError(f"ADB 设备 {serial} 未在线：{available.get(serial, '未找到')}")
        self.serial = serial
        self.identity = f"adb:{serial}"
        # Host only: resize to the calibration's original resolution after capture.
        self.output_size = size
        if capture_format not in {"png", "raw"}:
            raise ValueError("截图格式只能是 png 或 raw")
        self.capture_format = capture_format
        self._input_size = self._frame_size = None

    def bring_to_front(self):
        pass

    def _call(self, *args):
        return _call(self.executable, ['-s', self.serial, *args])

    def capture(self):
        self._input_size = self._frame_size = None
        frame = None
        if self.capture_format == 'raw':
            # Transport errors are not treated as bad pixels: stop rather than reissuing input.
            raw = self._call('exec-out', 'screencap')
            try:
                frame = decode_raw_frame(raw)
            except ValueError:
                # A nonstandard device only incurs the failed raw probe once per run.
                self.capture_format = 'png'
        if frame is None:
            raw = self._call('exec-out', 'screencap', '-p')
            try:
                with Image.open(BytesIO(raw)) as source:
                    frame = source.convert('RGB')
            except (OSError, ValueError) as exc:
                raise ReadError("ADB 未返回可用截图，请检查设备是否在运行") from exc
        if not 1.72 < frame.height / frame.width < 1.83 or frame.width < 240:
            raise ReadError(f"当前 Android 分辨率 {frame.size} 与 9:16 竖屏标定不符")
        self._input_size = frame.size
        if self.output_size and frame.size != self.output_size:
            frame = frame.resize(self.output_size, Image.Resampling.LANCZOS)
        self._frame_size = frame.size
        return frame

    def stop_requested(self):
        if os.name != 'nt':
            return False
        from ctypes import windll
        return bool(windll.user32.GetAsyncKeyState(0x77) & 0x8001)

    def _point(self, point):
        if self._frame_size is None or self._input_size is None:
            raise ReadError("没有可用于 ADB 点击的截图")
        x, y = point
        width, height = self._frame_size
        if not (0 <= x < width and 0 <= y < height):
            raise ReadError("ADB 点击超出已读取画面")
        if self.stop_requested():
            raise ReadError("已按 F8 停止")
        w, h = self._input_size
        return min(w-1, round((x + .5)*w/width - .5)), min(h-1, round((y + .5)*h/height - .5))

    def click(self, point):
        x, y = self._point(point)
        self._call('shell', 'input', 'tap', str(x), str(y))

    def scroll(self, point, delta):
        if not delta:
            return
        x, y = self._point(point)
        h = self._input_size[1]
        step = round(h * min(.38, .25 * abs(delta)/480))
        # Android swipes move the finger in the direction opposite to the visible list motion.
        end = max(8, min(h-9, y + (step if delta > 0 else -step)))
        self._call('shell', 'input', 'swipe', str(x), str(y), str(x), str(end), '280')
