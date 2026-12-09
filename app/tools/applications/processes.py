"""Process inspection (psutil)."""
from __future__ import annotations

from collections import defaultdict

import psutil

NOISE_PROCESSES = {
    "conhost.exe", "backgroundtaskhost.exe", "runtimebroker.exe", "searchhost.exe", "wmiprvse.exe",
    "svchost.exe", "dllhost.exe", "smartscreen.exe", "audiodg.exe", "werfault.exe", "sihost.exe",
    "taskhostw.exe", "searchprotocolhost.exe", "searchfilterhost.exe", "python.exe", "pythonw.exe",
}


def snapshot_processes() -> dict[int, tuple[str, float]]:
    """pid -> (lower-case image name, create_time)."""
    snap: dict[int, tuple[str, float]] = {}
    for p in psutil.process_iter(["name", "create_time"]):
        try:
            info = p.info
            if info.get("name"):
                snap[p.pid] = (info["name"].lower(), float(info.get("create_time") or 0.0))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return snap


def list_running_applications(name_filter: str | None = None, limit: int = 100) -> list[dict]:
    """Group running processes by image name. Names/counts only (no window titles, no command lines)."""
    groups: dict[str, list[int]] = defaultdict(list)
    for pid, (name, _ct) in snapshot_processes().items():
        if name_filter and name_filter.lower() not in name:
            continue
        groups[name].append(pid)
    rows = [{"process": n, "instances": len(pids), "pids": sorted(pids)[:5]} for n, pids in groups.items()]
    rows.sort(key=lambda r: r["process"])
    return rows[:limit]
