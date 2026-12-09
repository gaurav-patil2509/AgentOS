"""Resolve Windows known folders (handles OneDrive-redirected Desktop/Documents)."""
from __future__ import annotations

import ctypes
import sys
import uuid
from pathlib import Path

_KNOWN_FOLDER_GUIDS = {
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
}
_FALLBACK_NAMES = {"desktop": "Desktop", "documents": "Documents", "downloads": "Downloads"}


def _shget_known_folder(guid_str: str) -> Path | None:
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    u = uuid.UUID(guid_str)
    guid = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    path_ptr = ctypes.c_wchar_p()
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path_ptr))
    try:
        if hr != 0 or not path_ptr.value:
            return None
        return Path(path_ptr.value)
    finally:
        ole32.CoTaskMemFree(path_ptr)


def get_known_folder(name: str) -> Path | None:
    """Return the real path of desktop/documents/downloads/projects/home, or None if unknown."""
    key = name.strip().lower()
    if key == "home":
        return Path.home()
    if key == "projects":
        return Path.home() / "Projects"
    if key in _KNOWN_FOLDER_GUIDS:
        return _shget_known_folder(_KNOWN_FOLDER_GUIDS[key]) or (Path.home() / _FALLBACK_NAMES[key])
    return None


def default_allowed_directories() -> list[Path]:
    return [get_known_folder(n) for n in ("desktop", "documents", "downloads", "projects")]  # type: ignore[misc]
