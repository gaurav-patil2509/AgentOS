"""File tools: validate, open with default or chosen application, bounded project file listing."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from app.security.path_validator import PathValidationError
from app.tools.applications import launcher, windows
from app.tools.context import ToolContext
from app.tools.folders.folders import NOISE_DIRS, resolve_folder
from app.tools.results import ToolResult

# Opening these with the *default handler* would execute them, so it is refused.
EXECUTABLE_EXTENSIONS = {
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi",
    ".msp", ".scr", ".lnk", ".pif", ".hta", ".reg", ".jar", ".cpl", ".dll", ".appx", ".msix", ".url", ".gadget",
}
MAX_LIST_LIMIT = 100
MAX_SCAN_ENTRIES = 20000
MAX_SCAN_DEPTH = 6


def validate_file_path(ctx: ToolContext, path: str) -> ToolResult:
    try:
        p = ctx.validator.validate(path, kind="file")
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    return ToolResult.ok(f"'{p}' is an existing, approved file.", path=str(p), size_bytes=p.stat().st_size)


def _verify_file_window(file_path: Path, timeout: float):
    names = {file_path.name.lower(), file_path.stem.lower()}
    return windows.wait_for_window(lambda w: any(n and n in w.title.lower() for n in names), timeout)


def open_file(ctx: ToolContext, path: str) -> ToolResult:
    if (err := launcher._require_windows()) is not None:
        return err
    try:
        p = ctx.validator.validate(path, kind="file")
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    if p.suffix.lower() in EXECUTABLE_EXTENSIONS:
        return ToolResult.fail(
            "executable_blocked",
            f"Refusing to open '{p.name}' with its default handler because {p.suffix} files would be "
            "executed. Use open_file_with_application with an editor (e.g. VS Code) to view it instead.",
            path=str(p),
        )
    try:
        os.startfile(str(p))  # type: ignore[attr-defined]
    except OSError as exc:
        return ToolResult.fail("launch_failed", f"Windows could not open the file: {exc}", path=str(p))
    win = _verify_file_window(p, ctx.settings.launch_verify_timeout_seconds)
    if win:
        return ToolResult.ok(f"Opened '{p.name}' with its default application (window '{win.title}' observed).",
                             status="verified", path=str(p), verification_method="window_title")
    return ToolResult(True, f"Windows accepted the request to open '{p.name}' but no window showing the file "
                      "was observed (not all apps show the file name in the title).",
                      False, "dispatched_unverified", {"path": str(p)})


def open_file_with_application(ctx: ToolContext, path: str, application: str) -> ToolResult:
    if (err := launcher._require_windows()) is not None:
        return err
    try:
        p = ctx.validator.validate(path, kind="file")
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    res = ctx.apps.resolve(application)
    if res.entry is None:
        return ToolResult.fail(res.code, res.reason, candidates=res.candidates)
    entry = res.entry
    if launcher.is_shell_like(entry):
        return ToolResult.fail("application_blocked", f"'{entry.name}' is a shell/script host and may not be "
                               "used to open files.")
    exe = launcher.executable_for(entry)
    if exe is None:
        return ToolResult.fail("cannot_pass_file", f"'{entry.name}' is a packaged app (or its executable could "
                               "not be resolved) so a file argument cannot be passed to it.")
    try:
        launcher.spawn_with_args(exe, [str(p)])
    except OSError as exc:
        return ToolResult.fail("launch_failed", f"Could not start '{entry.name}': {exc}", path=str(p))
    win = _verify_file_window(p, max(ctx.settings.launch_verify_timeout_seconds, 10.0))
    if win:
        return ToolResult.ok(f"Opened '{p.name}' in {entry.name} (window '{win.title}' observed).",
                             status="verified", path=str(p), application=entry.name,
                             verification_method="window_title")
    return ToolResult(True, f"{entry.name} was started with '{p.name}' but no window showing the file was observed.",
                      False, "dispatched_unverified", {"path": str(p), "application": entry.name})


def list_project_files(ctx: ToolContext, project: str, extension: str | None = None,
                       name_contains: str | None = None, limit: int = 25) -> ToolResult:
    """Bounded, read-only candidate listing used to disambiguate 'open a file from project X'."""
    r = resolve_folder(ctx, project)
    if r.path is None:
        return ToolResult.fail(r.code, r.message, target=project, candidates=r.candidates)
    limit = max(1, min(limit, MAX_LIST_LIMIT))
    ext = ("." + extension.lstrip(".")).lower() if extension else None
    needle = name_contains.lower() if name_contains else None
    matches: list[tuple[int, str]] = []
    scanned, truncated = 0, False
    root = r.path
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirs[:] = [d for d in dirs if d.lower() not in NOISE_DIRS and not d.startswith(".")] if depth < MAX_SCAN_DEPTH else []
        for f in files:
            scanned += 1
            if scanned > MAX_SCAN_ENTRIES:
                truncated = True
                break
            if ctx.validator.is_blocked_name(f):
                continue
            if ext and not f.lower().endswith(ext):
                continue
            if needle and needle not in f.lower():
                continue
            rel = str((Path(dirpath) / f).relative_to(root))
            matches.append((depth, rel))
        if truncated:
            break
    matches.sort()
    shown = [m[1] for m in matches[:limit]]
    return ToolResult.ok(
        f"Found {len(matches)} matching file(s) in '{root}'" + (f"; showing first {len(shown)}." if len(matches) > len(shown) else "."),
        root=str(root), total_matches=len(matches), files=shown,
        truncated=truncated or len(matches) > len(shown),
    )
