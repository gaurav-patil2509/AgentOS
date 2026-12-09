"""Launch applications and VERIFY the result by observing processes/windows."""
from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

from app.tools.applications import windows
from app.tools.applications.discovery import (
    SHELL_LIKE, AppEntry, ApplicationIndex, exe_stem, resolve_shortcut_target,
)
from app.tools.applications.processes import NOISE_PROCESSES, snapshot_processes
from app.tools.results import ToolResult

log = logging.getLogger(__name__)

DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
NO_WINDOW = 0x08000000


def _require_windows() -> ToolResult | None:
    if not windows.is_windows():
        return ToolResult.fail("unsupported_platform", "This tool only works on Windows.")
    return None


# ------------------------------------------------------------------ dispatch
def dispatch(entry: AppEntry) -> None:
    """Start an application without arguments (ShellExecute handles UAC, shortcuts, packaged apps)."""
    if entry.launch_kind == "appsfolder":
        os.startfile("shell:AppsFolder\\" + entry.target)  # type: ignore[attr-defined]
    else:
        os.startfile(entry.target)  # type: ignore[attr-defined]


def spawn_with_args(exe: str, args: list[str]) -> subprocess.Popen:
    """Start a GUI program with explicit, already validated arguments (no shell)."""
    return subprocess.Popen(
        [exe, *args], creationflags=DETACHED, close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def executable_for(entry: AppEntry) -> str | None:
    """Best-effort real executable path (needed when launching with arguments)."""
    if entry.launch_kind == "exe":
        return entry.target
    if entry.launch_kind == "shortcut":
        target = resolve_shortcut_target(entry.target)
        return target if target and Path(target).exists() else None
    return None


def is_shell_like(entry: AppEntry) -> bool:
    exe = executable_for(entry) or entry.target
    return exe_stem(exe) in SHELL_LIKE or entry.name.lower() in {"command prompt", "windows powershell"}


# -------------------------------------------------------------- verification
def verify_process(entry: AppEntry, before: dict[int, tuple[str, float]], t0: float, timeout: float):
    expected = set(entry.process_names)
    deadline = time.monotonic() + timeout
    while True:
        now = snapshot_processes()
        new = {n for pid, (n, ct) in now.items() if (pid not in before or ct >= t0 - 0.5)
               and ((n in expected) if expected else (n not in NOISE_PROCESSES))}
        if new:
            return True, "new_process", f"New process observed: {', '.join(sorted(new))}"
        if expected:
            running = {n for n, _ in now.values()} & expected
            if running:
                titled = [w for w in windows.list_visible_windows()
                          if any(now.get(w.pid, ("",))[0] == r for r in running)]
                if titled:
                    return True, "existing_instance_window", (
                        f"Application already had a visible window ({titled[0].class_name}); "
                        "it may have been running before this request."
                    )
        if time.monotonic() >= deadline:
            return False, "none", "No matching new process or window was observed in time."
        time.sleep(0.4)


# ------------------------------------------------------------------ public API
def launch_application(index: ApplicationIndex, name: str, verify_timeout: float = 8.0) -> ToolResult:
    if (err := _require_windows()) is not None:
        return err
    res = index.resolve(name)
    if res.entry is None:
        return ToolResult.fail(res.code, res.reason, candidates=res.candidates)
    entry = res.entry
    before, t0 = snapshot_processes(), time.time()
    try:
        dispatch(entry)
    except OSError as exc:
        return ToolResult.fail("launch_failed", f"Windows refused to start '{entry.name}': {exc}",
                               application=entry.name)
    verified, method, evidence = verify_process(entry, before, t0, verify_timeout)
    base = {"application": entry.name, "source": entry.source, "verification_method": method, "evidence": evidence}
    if verified:
        return ToolResult.ok(f"Launched '{entry.name}'. {evidence}", verified=True, status="verified", **base)
    return ToolResult(True, f"Launch of '{entry.name}' was requested but could NOT be confirmed: {evidence} "
                      "(it may still be starting, or waiting for a UAC prompt).",
                      False, "dispatched_unverified", base)
