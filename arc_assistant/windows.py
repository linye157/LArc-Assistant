from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from .vision import ReadError


def _win():
    if sys.platform != "win32":
        raise ReadError("雷电窗口操作需在 Windows 上运行")
    user = ctypes.WinDLL("user32", use_last_error=True)
    for name, argtypes, result in (
        ("GetForegroundWindow", [], wintypes.HWND),
        ("FindWindowExW", [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR],
         wintypes.HWND),
        ("WindowFromPoint", [wintypes.POINT], wintypes.HWND),
        ("GetAncestor", [wintypes.HWND, wintypes.UINT], wintypes.HWND),
        ("IsWindow", [wintypes.HWND], wintypes.BOOL),
        ("IsIconic", [wintypes.HWND], wintypes.BOOL),
        ("IsWindowVisible", [wintypes.HWND], wintypes.BOOL),
        ("GetWindowTextLengthW", [wintypes.HWND], ctypes.c_int),
        ("GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("SetForegroundWindow", [wintypes.HWND], wintypes.BOOL),
        ("GetClientRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        ("ClientToScreen", [wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
        ("GetAsyncKeyState", [ctypes.c_int], ctypes.c_short),
        ("SetCursorPos", [ctypes.c_int, ctypes.c_int], wintypes.BOOL),
        ("mouse_event", [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                         ctypes.c_size_t], None),
    ):
        func = getattr(user, name)
        func.argtypes, func.restype = argtypes, result
    return user


def activate_dpi_awareness():
    if sys.platform == "win32":
        user = _win()
        try:
            fn = user.SetProcessDpiAwarenessContext
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = wintypes.BOOL
            fn(ctypes.c_void_p(-4))
        except AttributeError:
            user.SetProcessDPIAware()


def windows(query):
    user = _win()
    matches = []
    needle = query.casefold().strip()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def collect(handle, unused):
        length = user.GetWindowTextLengthW(handle)
        if length and user.IsWindowVisible(handle):
            buffer = ctypes.create_unicode_buffer(length + 1)
            user.GetWindowTextW(handle, buffer, len(buffer))
            if needle in buffer.value.casefold():
                matches.append((int(handle), buffer.value))
        return True

    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.EnumWindows.restype = wintypes.BOOL
    user.EnumWindows(collect, 0)
    return sorted(matches, key=lambda entry: entry[1])


class LDWindow:
    """Capture and click a visible emulator client area using Windows APIs."""

    def __init__(self, handle, viewport=(0, 0, 1, 1)):
        if viewport != "auto" and (
            len(viewport) != 4 or not all(0 <= k <= 1 for k in viewport)
            or viewport[0] >= viewport[2] or viewport[1] >= viewport[3]
        ):
            raise ReadError("模拟器画面范围无效")
        self.handle = int(handle)
        self.viewport = viewport
        self.user = _win()

    def bring_to_front(self):
        self.user.SetForegroundWindow(self.handle)

    def _owns(self, x, y):
        hwnd = self.user.WindowFromPoint(wintypes.POINT(x, y))
        return bool(hwnd) and self.user.GetAncestor(hwnd, 2) == self.handle

    def _client_bounds(self, handle):
        rect = wintypes.RECT()
        origin = wintypes.POINT()
        if not (self.user.GetClientRect(handle, ctypes.byref(rect)) and
                self.user.ClientToScreen(handle, ctypes.byref(origin))):
            raise ReadError("无法读取雷电窗口位置")
        return origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom

    def geometry(self):
        if not self.user.IsWindow(self.handle) or self.user.IsIconic(self.handle):
            raise ReadError("雷电窗口已关闭或最小化")
        x, y, right, bottom = self._client_bounds(self.handle)
        if self.viewport == "auto":
            render = self.user.FindWindowExW(self.handle, None, "RenderWindow", None)
            if render and self.user.IsWindowVisible(render):
                a, b, c, d = self._client_bounds(render)
                if x <= a < c <= right and y <= b < d <= bottom:
                    return a, b, c, d
            raise ReadError("未找到雷电游戏画面，请打开游戏或手动标定游戏画面边界")
        a, b, c, d = self.viewport
        width, height = right - x, bottom - y
        return x + round(a * width), y + round(b * height), x + round(c * width), y + round(d * height)

    def capture(self):
        from PIL import ImageGrab
        self.last_bbox = None
        x1, y1, x2, y2 = self.geometry()
        if x2 - x1 < 240 or y2 - y1 < 350:
            raise ReadError("雷电窗口可视区域过小")
        dots = ((x1+10, y1+10), (x2-10, y1+10), (x1+10, y2-10), (x2-10, y2-10),
                ((x1+x2)//2, (y1+y2)//2))
        if any(not self._owns(x, y) for x, y in dots):
            raise ReadError("雷电窗口被遮挡或超出屏幕")
        snapshot = ImageGrab.grab(bbox=(x1, y1, x2, y2), all_screens=True).convert("RGB")
        if self.geometry() != (x1, y1, x2, y2):
            raise ReadError("截图期间雷电窗口移动或缩放")
        self.last_bbox = (x1, y1, x2, y2)
        return snapshot

    def stop_requested(self):
        return bool(self.user.GetAsyncKeyState(0x77) & 0x8001)  # F8

    def _position(self, point):
        x1, y1, x2, y2 = self.geometry()
        if getattr(self, "last_bbox", None) != (x1, y1, x2, y2):
            raise ReadError("截图后雷电窗口移动或缩放")
        x, y = point[0] + x1, point[1] + y1
        if (not x1 <= x < x2 or not y1 <= y < y2 or not self._owns(x, y)
                or self.user.GetForegroundWindow() != self.handle):
            raise ReadError("雷电不是前台窗口，或点击目标被遮挡")
        if self.stop_requested():
            raise ReadError("已按 F8 停止")
        return x, y

    def click(self, point):
        x, y = self._position(point)
        if not self.user.SetCursorPos(x, y):
            raise ReadError("无法移动 Windows 鼠标")
        self.user.mouse_event(0x0002, 0, 0, 0, 0)
        self.user.mouse_event(0x0004, 0, 0, 0, 0)

    def scroll(self, point, delta):
        x, y = self._position(point)
        if not self.user.SetCursorPos(x, y):
            raise ReadError("无法移动 Windows 鼠标")
        self.user.mouse_event(0x0800, 0, 0, delta & 0xffffffff, 0)
