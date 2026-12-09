"""Win32 window enumeration via ctypes (no extra dependency). Returns [] off Windows."""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    pid: int


def is_windows() -> bool:
    return sys.platform == "win32"


def list_visible_windows() -> list[WindowInfo]:
    if not is_windows():
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

    found: list[WindowInfo] = []

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.append(WindowInfo(int(hwnd or 0), title.value, cls.value, int(pid.value)))
        return True

    user32.EnumWindows(enum_proc(_cb), 0)
    return found


def wait_for_window(
    predicate: Callable[[WindowInfo], bool], timeout: float, interval: float = 0.3
) -> WindowInfo | None:
    """Poll visible windows until one matches `predicate` or the timeout expires."""
    deadline = time.monotonic() + timeout
    while True:
        for w in list_visible_windows():
            if predicate(w):
                return w
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)
