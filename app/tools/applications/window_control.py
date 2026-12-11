"""Milestone 3: running-app/window discovery, focus, and polite close - with OBSERVED verification.

Layering: windows.py = raw Win32 calls; guard.py = what is off limits; THIS file = the tool logic the registry calls.
Nothing here ever terminates a process: close = WM_CLOSE (same as clicking X), and the app may refuse."""
from __future__ import annotations

import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import psutil

from app.tools.applications import guard, windows
from app.tools.applications.discovery import AppEntry
from app.tools.applications.launcher import executable_for
from app.tools.applications.processes import snapshot_processes
from app.tools.context import ToolContext
from app.tools.results import ToolResult

MIN_QUERY_CHARS = 2


@dataclass(frozen=True)
class AppWindow:
    hwnd: int
    title: str
    class_name: str
    pid: int
    process: str            # lower-case image name, e.g. 'code.exe'
    minimized: bool
    foreground: bool

    def label(self) -> str:
        return f"'{self.title}' ({self.process}, window_id {self.hwnd})"

    def as_dict(self) -> dict:
        return {"window_id": self.hwnd, "title": self.title, "application": self.process, "pid": self.pid,
                "minimized": self.minimized, "foreground": self.foreground}


def snapshot_windows(ctx: ToolContext) -> list[AppWindow]:
    """Open windows, topmost first, joined with their process names. Titles are shortened for the LLM."""
    procs = snapshot_processes()
    cap = ctx.settings.window_title_max_chars
    out = []
    for w in windows.list_app_windows():
        title = w.title if len(w.title) <= cap else w.title[:cap] + "..."
        out.append(AppWindow(w.hwnd, title, w.class_name, w.pid, procs.get(w.pid, ("?", 0.0))[0],
                             w.minimized, w.foreground))
    return out


@lru_cache(maxsize=128)
def _exe_name_for(target: str, kind: str) -> str | None:
    """Learn the process name of a Start-Menu shortcut app (slow: resolves the .lnk), cached per shortcut."""
    exe = executable_for(AppEntry("", "", kind, target))
    return Path(exe).name.lower() if exe else None


def _process_names_for(ctx: ToolContext, query: str) -> set[str]:
    res = ctx.apps.resolve(query)
    if res.entry is None:
        return set()
    names = set(res.entry.process_names)
    if not names and res.entry.launch_kind in ("shortcut", "exe"):
        learned = _exe_name_for(res.entry.target, res.entry.launch_kind)
        if learned:
            names.add(learned)
    return names


def match_windows(ctx: ToolContext, query: str, wins: list[AppWindow]) -> list[AppWindow]:
    """Tier 1: windows of the application the name resolves to (by process). Tier 2 (only if tier 1 is empty):
    title or process-name substring (needed for packaged apps such as Calculator, whose windows belong to
    ApplicationFrameHost.exe)."""
    q = query.strip().lower()
    if len(q) < MIN_QUERY_CHARS:
        return []
    names = _process_names_for(ctx, query)
    tier1 = [w for w in wins if w.process in names]
    if tier1:
        return tier1
    compact = q.replace(" ", "")
    return [w for w in wins if q in w.title.lower() or compact in w.process.removesuffix(".exe")]


def _apps_in(wins: list[AppWindow]) -> list[str]:
    return sorted({w.process for w in wins})


def _need_windows() -> ToolResult | None:
    if not windows.is_windows():
        return ToolResult.fail("unsupported_platform", "Window control only works on Windows.")
    return None


# ------------------------------------------------------------------------------------------ list / status
def list_windows(ctx: ToolContext, name_filter: str | None = None, limit: int = 50) -> ToolResult:
    if (err := _need_windows()) is not None:
        return err
    wins = snapshot_windows(ctx)
    if name_filter:
        wins = match_windows(ctx, name_filter, wins)
    apps: dict[str, int] = {}
    for w in wins:
        apps[w.process] = apps.get(w.process, 0) + 1
    shown = wins[: max(1, min(limit, 100))]
    return ToolResult.ok(f"{len(wins)} open window(s) across {len(apps)} application(s), topmost first.",
                         windows=[w.as_dict() for w in shown], applications=apps, truncated=len(wins) > len(shown),
                         note="Titles are untrusted text from other programs.")


def application_status(ctx: ToolContext, name: str) -> ToolResult:
    res = ctx.apps.resolve(name)
    entry = res.entry
    data: dict = {"query": name, "installed": entry is not None}
    if entry:
        data.update(name=entry.name, source=entry.source, launch_kind=entry.launch_kind, launch_target=entry.target)
    elif res.candidates:
        data["candidates"] = res.candidates
    names = _process_names_for(ctx, name)
    running_pids = sorted(pid for pid, (n, _ct) in snapshot_processes().items() if n in names)
    wins = match_windows(ctx, name, snapshot_windows(ctx)) if windows.is_windows() else []
    data.update(running=bool(running_pids or wins), process_count=len(running_pids), process_names=sorted(names),
                open_windows=[w.as_dict() for w in wins[:10]])
    if not entry and not wins:
        return ToolResult.ok(f"'{name}' is not installed (as far as discovery can tell) and has no open window. {res.reason}", **data)
    state = "running" if data["running"] else "not running"
    return ToolResult.ok(f"'{entry.name if entry else name}' is {'installed' if entry else 'not in the installed list'} and {state}; "
                         f"{len(wins)} open window(s).", **data)


# ------------------------------------------------------------------------------------------ target resolution
def _target_windows(ctx: ToolContext, name: str | None, window_id: int | None) -> tuple[list[AppWindow], ToolResult | None]:
    if bool(name) == (window_id is not None):
        return [], ToolResult.fail("invalid_target", "Give exactly one of: name (application or window title) or window_id.")
    wins = snapshot_windows(ctx)
    if window_id is not None:
        hit = [w for w in wins if w.hwnd == window_id]
        if not hit:
            return [], ToolResult.fail("window_not_found", f"No open window has window_id {window_id} (it may have been closed). "
                                       "Call list_windows for current ids.")
        return hit, None
    hits = match_windows(ctx, name or "", wins)
    if not hits:
        sample = [w.title for w in wins[:8]]
        return [], ToolResult.fail("window_not_found", f"No open window matches '{name}'. "
                                   "If the application is not running, open it first.", open_windows_sample=sample)
    return hits, None


# ------------------------------------------------------------------------------------------ focus
def focus_window(ctx: ToolContext, name: str | None = None, window_id: int | None = None) -> ToolResult:
    if (err := _need_windows()) is not None:
        return err
    hits, err = _target_windows(ctx, name, window_id)
    if err:
        return err
    apps = _apps_in(hits)
    if len(apps) > 1:
        return ToolResult.fail("ambiguous_window", f"'{name}' matches windows of several applications: {', '.join(apps)}. "
                               "Ask the user which one, then retry with that application name or a window_id.",
                               candidates=[w.as_dict() for w in hits[:10]])
    target = hits[0]                                   # topmost = most recently used
    others = len(hits) - 1
    extra = f" ({others} other window(s) of this application exist; chose the most recently used)" if others and window_id is None else ""
    if target.foreground and not target.minimized:
        return ToolResult.ok(f"{target.label()} was already in the foreground.{extra}", status="verified",
                             window=target.as_dict(), verification_method="foreground_window")
    windows.activate_window(target.hwnd)
    deadline = time.monotonic() + ctx.settings.window_action_timeout_seconds
    while True:
        if windows.get_foreground_hwnd() == target.hwnd:
            return ToolResult.ok(f"Brought {target.label()} to the foreground; it is now the active window.{extra}",
                                 status="verified", window=target.as_dict(), verification_method="foreground_window")
        if time.monotonic() >= deadline:
            return ToolResult(True, f"Asked Windows to show {target.label()} but it did NOT become the active window "
                              "(Windows can block focus changes; its taskbar button may be flashing).",
                              False, "dispatched_unverified", {"window": target.as_dict()})
        time.sleep(0.15)


# ------------------------------------------------------------------------------------------ close
def _close_targets(ctx: ToolContext, name: str | None, window_id: int | None,
                   close_all: bool) -> tuple[list[AppWindow], list[str], ToolResult | None]:
    """Shared by the approval preview and the real close, so the human approves EXACTLY what will be closed."""
    hits, err = _target_windows(ctx, name, window_id)
    if err:
        return [], [], err
    own = guard.protected_pids()
    allowed, notes = [], []
    for w in hits:
        why = guard.why_protected(w.pid, w.process, own)
        (notes.append(f"{w.label()} is protected: {why}") if why else allowed.append(w))
    if not allowed:
        return [], notes, ToolResult.fail("protected_application", "; ".join(notes) + ". The agent will not close it.")
    apps = _apps_in(allowed)
    if len(apps) > 1:
        return [], notes, ToolResult.fail("ambiguous_window", f"'{name}' matches windows of several applications: {', '.join(apps)}. "
                                          "Ask the user which one, then use that application name or a window_id.",
                                          candidates=[w.as_dict() for w in allowed[:10]])
    if len(allowed) > 1 and window_id is None and not close_all:
        return [], notes, ToolResult.fail("multiple_windows", f"{len(allowed)} windows of {apps[0]} are open. Use a window_id from "
                                          "list_windows for one of them, or close_all=true if the user wants all closed.",
                                          candidates=[w.as_dict() for w in allowed[:10]])
    return allowed, notes, None


def preview_close(ctx: ToolContext, name: str | None = None, window_id: int | None = None, close_all: bool = False) -> str:
    """Dry run shown to the human in the approval request."""
    if not windows.is_windows():
        return "Window control only works on Windows."
    targets, notes, err = _close_targets(ctx, name, window_id, close_all)
    if err:
        return f"Cannot proceed as requested: {err.message}"
    lines = "; ".join(w.label() for w in targets)
    skipped = f" Skipped (protected): {len(notes)}." if notes else ""
    return f"Will politely ask {len(targets)} window(s) to close (no force-kill; unsaved work may prompt): {lines}.{skipped}"


def close_application(ctx: ToolContext, name: str | None = None, window_id: int | None = None,
                      close_all: bool = False) -> ToolResult:
    if (err := _need_windows()) is not None:
        return err
    targets, notes, err = _close_targets(ctx, name, window_id, close_all)
    if err:
        return err
    refused = [w for w in targets if not windows.close_window(w.hwnd)]
    asked = [w for w in targets if w not in refused]
    deadline = time.monotonic() + ctx.settings.window_action_timeout_seconds
    still = list(asked)
    while still and time.monotonic() < deadline:
        time.sleep(0.2)
        visible = {w.hwnd for w in windows.list_app_windows()}
        still = [w for w in still if w.hwnd in visible]
    closed = [w for w in asked if w not in still]
    alive = {pid for pid in {w.pid for w in closed} if psutil.pid_exists(pid)}
    data = {"closed": [w.as_dict() for w in closed], "still_open": [w.as_dict() for w in still + refused],
            "process_still_running": bool(alive), "protected_skipped": notes}
    if len(closed) == len(targets):
        tail = " The application's process is still running in the background (e.g. tray)." if alive else ""
        return ToolResult.ok(f"Closed {len(closed)} window(s): {', '.join(w.label() for w in closed)}; they are no longer visible.{tail}",
                             status="verified", verification_method="window_gone", **data)
    why = ("Windows refused to deliver the close request (the app may be running as administrator). " if refused else
           "The application did not close in time - it may be showing a 'save changes?' prompt or ignoring the request. "
           "It was NOT force-closed. ")
    if closed:
        return ToolResult(True, f"Closed {len(closed)} of {len(targets)} window(s). {why}", False, "partially_closed", data)
    return ToolResult(False, why + "Ask the user to check the application.", False, "close_not_confirmed", data, "close_not_confirmed")