"""Win32 window layer via ctypes (no extra dependency): enumerate, focus and close windows. Safe no-ops off Windows."""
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
    minimized: bool = False  # filled by list_app_windows()
    foreground: bool = False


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

# ====================================================================== Milestone 3: focus / close / "real" windows
GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = 0x00000080, 0x00040000
DWMWA_CLOAKED = 14
SW_RESTORE = 9
WM_CLOSE = 0x0010
# Desktop/taskbar plumbing that is "visible" but is not something a user would call an open window.
SHELL_WINDOW_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
    "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow",
}
_API: dict = {}


def _win():
    """Load user32/kernel32/dwmapi once, with explicit argtypes/restypes (default int restype truncates 64-bit handles)."""
    if _API:
        return _API["v"]
    import ctypes
    from ctypes import wintypes

    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    d = ctypes.WinDLL("dwmapi", use_last_error=True)
    H, B, D, I = wintypes.HWND, wintypes.BOOL, wintypes.DWORD, ctypes.c_int
    for fn, args, res in (
        ("GetForegroundWindow", [], H), ("IsIconic", [H], B), ("IsWindow", [H], B), ("IsWindowVisible", [H], B),
        ("ShowWindow", [H, I], B), ("BringWindowToTop", [H], B), ("SetForegroundWindow", [H], B),
        ("PostMessageW", [H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], B),
        ("GetWindow", [H, wintypes.UINT], H), ("AttachThreadInput", [D, D, B], B),
        ("GetWindowThreadProcessId", [H, ctypes.POINTER(D)], D), ("GetWindowTextLengthW", [H], I),
        ("GetWindowTextW", [H, wintypes.LPWSTR, I], I), ("GetClassNameW", [H, wintypes.LPWSTR, I], I),
    ):
        f = getattr(u, fn)
        f.argtypes, f.restype = args, res
    getlong = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
    getlong.argtypes, getlong.restype = [H, I], ctypes.c_ssize_t
    u.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(B, H, wintypes.LPARAM), wintypes.LPARAM]
    k.GetCurrentThreadId.argtypes, k.GetCurrentThreadId.restype = [], D
    d.DwmGetWindowAttribute.argtypes = [H, D, ctypes.c_void_p, D]
    d.DwmGetWindowAttribute.restype = ctypes.c_long
    _API["v"] = (ctypes, wintypes, u, k, d, getlong)
    return _API["v"]


def list_app_windows() -> list[WindowInfo]:
    """Windows a person would call 'open windows', TOPMOST FIRST (EnumWindows returns z-order).

    Filters out invisible, untitled, owned (dialogs), tool, cloaked (suspended UWP / other virtual desktop) windows
    and desktop/taskbar plumbing. Minimized windows ARE included (they are still open)."""
    if not is_windows():
        return []
    ctypes, wintypes, u, _k, d, getlong = _win()
    fg = int(u.GetForegroundWindow() or 0)
    found: list[WindowInfo] = []

    def _cb(hwnd, _lparam):
        try:
            if not u.IsWindowVisible(hwnd):
                return True
            length = u.GetWindowTextLengthW(hwnd)
            if length == 0 or u.GetWindow(hwnd, GW_OWNER):
                return True
            ex = getlong(hwnd, GWL_EXSTYLE)
            if ex & WS_EX_TOOLWINDOW and not ex & WS_EX_APPWINDOW:
                return True
            cloaked = wintypes.DWORD(0)
            if d.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                return True
            cls = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(hwnd, cls, 256)
            if cls.value in SHELL_WINDOW_CLASSES:
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            u.GetWindowTextW(hwnd, title, length + 1)
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = int(hwnd or 0)
            found.append(WindowInfo(h, title.value, cls.value, int(pid.value), bool(u.IsIconic(hwnd)), h == fg))
        except Exception:  # an exception must never escape a ctypes callback
            pass
        return True

    u.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_cb), 0)
    return found


def get_foreground_hwnd() -> int:
    if not is_windows():
        return 0
    return int(_win()[2].GetForegroundWindow() or 0)


def is_window(hwnd: int) -> bool:
    return is_windows() and bool(_win()[2].IsWindow(hwnd))


def activate_window(hwnd: int) -> bool:
    """Restore (if minimized) and request foreground. Windows only lets the foreground thread do this, so we
    briefly attach our input queue to it. The CALLER must verify with get_foreground_hwnd(): True here means
    'the calls ran', not 'the window is in front'."""
    if not is_windows():
        return False
    _c, _w, u, k, _d, _g = _win()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, SW_RESTORE)
    me = k.GetCurrentThreadId()
    fg = u.GetForegroundWindow()
    threads = {u.GetWindowThreadProcessId(fg, None) if fg else 0, u.GetWindowThreadProcessId(hwnd, None)} - {0, me}
    attached = [t for t in threads if u.AttachThreadInput(me, t, True)]
    try:
        u.BringWindowToTop(hwnd)
        return bool(u.SetForegroundWindow(hwnd))
    finally:
        for t in attached:
            u.AttachThreadInput(me, t, False)


def close_window(hwnd: int) -> bool:
    """Ask the window to close, exactly like clicking its X (WM_CLOSE). The app may refuse (e.g. 'save changes?').
    This never terminates a process."""
    return is_windows() and bool(_win()[2].PostMessageW(hwnd, WM_CLOSE, 0, 0))