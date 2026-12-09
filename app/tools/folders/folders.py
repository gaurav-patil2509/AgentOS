"""Folder tools: resolve names/paths safely, open in Explorer or VS Code, verify by window title."""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from app.security.path_validator import PathValidationError
from app.tools.applications import launcher, windows
from app.tools.applications.processes import snapshot_processes
from app.tools.context import ToolContext
from app.tools.results import ToolResult
from app.tools.system.known_folders import get_known_folder

NOISE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env", "dist", "build",
              ".mypy_cache", ".pytest_cache", ".idea", ".vscode", "site-packages"}
KNOWN_ALIASES = {"desktop": "desktop", "documents": "documents", "my documents": "documents",
                 "downloads": "downloads", "projects": "projects", "home": "home"}
MAX_SCAN_DEPTH = 3
MAX_CANDIDATES = 10


@dataclass
class FolderResolution:
    path: Path | None = None
    code: str = "ok"
    message: str = ""
    candidates: list[str] = field(default_factory=list)


def _looks_like_path(text: str) -> bool:
    return bool(re.search(r"[\\/]", text) or re.match(r"^[A-Za-z]:", text) or text.startswith(("~", "%")))


def validate_folder_path(ctx: ToolContext, path: str) -> ToolResult:
    try:
        p = ctx.validator.validate(path, kind="dir")
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    return ToolResult.ok(f"'{p}' is an existing, approved folder.", path=str(p))


def find_folder_by_name(ctx: ToolContext, name: str, limit: int = MAX_CANDIDATES) -> list[Path]:
    """Known folders -> configured projects -> bounded-depth scan of allowed roots (never the whole disk)."""
    key = name.strip().lower()
    hits: list[Path] = []

    def add(p: Path) -> None:
        try:
            ctx.validator.validate(str(p), kind="dir")
        except PathValidationError:
            return
        rp = p.resolve()
        if rp not in hits:
            hits.append(rp)

    if key in KNOWN_ALIASES and (kf := get_known_folder(KNOWN_ALIASES[key])):
        add(kf)
    for proj, path in ctx.project_map().items():
        if proj.lower() == key:
            add(path)
    if hits:
        return hits[:limit]

    for root in ctx.validator.allowed_roots:
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for dirpath, dirs, _files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if d.lower() not in NOISE_DIRS and not d.startswith(".")]
            if len(Path(dirpath).parts) - base_depth >= MAX_SCAN_DEPTH:
                dirs[:] = []
            for d in dirs:
                if d.lower() == key:
                    add(Path(dirpath) / d)
            if len(hits) >= limit:
                return hits
    if not hits:  # near misses (typos) among configured projects only
        for close in difflib.get_close_matches(key, [p.lower() for p in ctx.project_map()], n=3, cutoff=0.8):
            for proj, path in ctx.project_map().items():
                if proj.lower() == close:
                    add(path)
    return hits[:limit]


def resolve_folder(ctx: ToolContext, target: str) -> FolderResolution:
    text = (target or "").strip().strip('"')
    if not text:
        return FolderResolution(code="empty_path", message="No folder was specified.")
    key = text.lower()
    candidate: Path | None = None
    if key in KNOWN_ALIASES:
        candidate = get_known_folder(KNOWN_ALIASES[key])
    else:
        for proj, path in ctx.project_map().items():
            if proj.lower() == key:
                candidate = path
                break
    if candidate is None and _looks_like_path(text):
        candidate = Path(text)
    if candidate is not None:
        try:
            return FolderResolution(ctx.validator.validate(str(candidate), kind="dir"))
        except PathValidationError as e:
            return FolderResolution(code=e.code, message=e.message)

    found = find_folder_by_name(ctx, text)
    if len(found) == 1:
        return FolderResolution(found[0])
    if len(found) > 1:
        return FolderResolution(code="ambiguous_folder", candidates=[str(p) for p in found],
                                message=f"Several folders are named '{text}'. Ask the user which one.")
    return FolderResolution(code="folder_not_found",
                            message=f"No approved folder named '{text}' was found "
                                    "(searched known folders, configured projects and approved directories).")


def _folder_failure(r: FolderResolution, target: str) -> ToolResult:
    return ToolResult.fail(r.code, r.message, target=target, candidates=r.candidates)


# --------------------------------------------------------------------- open
def open_folder_in_explorer(ctx: ToolContext, target: str) -> ToolResult:
    if (err := launcher._require_windows()) is not None:
        return err
    r = resolve_folder(ctx, target)
    if r.path is None:
        return _folder_failure(r, target)
    folder = r.path
    try:
        subprocess.Popen(["explorer.exe", str(folder)], close_fds=True)
    except OSError as exc:
        return ToolResult.fail("launch_failed", f"Could not start Explorer: {exc}", path=str(folder))
    name = folder.name or str(folder)
    win = windows.wait_for_window(
        lambda w: w.class_name == "CabinetWClass" and (name.lower() in w.title.lower() or str(folder).lower() in w.title.lower()),
        ctx.settings.launch_verify_timeout_seconds,
    )
    if win:
        return ToolResult.ok(f"Opened '{folder}' in File Explorer (window '{win.title}' observed).",
                             status="verified", path=str(folder), verification_method="window_title")
    return ToolResult(True, f"Explorer was asked to open '{folder}' but no matching Explorer window was observed.",
                      False, "dispatched_unverified", {"path": str(folder)})


open_folder = open_folder_in_explorer  # spec name: generic folder opening == Explorer


def find_vscode_executable(ctx: ToolContext) -> str | None:
    res = ctx.apps.resolve("visual studio code")
    if res.entry is not None:
        exe = launcher.executable_for(res.entry)
        if exe and Path(exe).exists():
            return exe
    code = shutil.which("code")
    if code:  # .../Microsoft VS Code/bin/code.cmd -> ../Code.exe
        sibling = Path(code).resolve().parent.parent / "Code.exe"
        if sibling.exists():
            return str(sibling)
    return None


def open_folder_in_vscode(ctx: ToolContext, target: str) -> ToolResult:
    if (err := launcher._require_windows()) is not None:
        return err
    r = resolve_folder(ctx, target)
    if r.path is None:
        return _folder_failure(r, target)
    exe = find_vscode_executable(ctx)
    if exe is None:
        return ToolResult.fail("app_not_found", "Visual Studio Code was not found. Install it or add an "
                               "APP_MAPPINGS entry for 'vscode' with its Code.exe path.")
    folder = r.path
    before, _t0 = snapshot_processes(), None
    try:
        launcher.spawn_with_args(exe, [str(folder)])
    except OSError as exc:
        return ToolResult.fail("launch_failed", f"Could not start VS Code: {exc}", path=str(folder))
    name = (folder.name or str(folder)).lower()
    win = windows.wait_for_window(
        lambda w: "visual studio code" in w.title.lower() and name in w.title.lower(),
        max(ctx.settings.launch_verify_timeout_seconds, 12.0),
    )
    if win:
        return ToolResult.ok(f"Opened '{folder}' in VS Code (window '{win.title}' observed).",
                             status="verified", path=str(folder), verification_method="window_title")
    started = any(n == "code.exe" for n, _ in snapshot_processes().values())
    return ToolResult(True, f"VS Code was asked to open '{folder}' but no matching window was observed"
                      + (" (Code.exe is running)." if started else "."),
                      False, "dispatched_unverified", {"path": str(folder), "code_process_running": started})
