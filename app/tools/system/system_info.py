from __future__ import annotations

import platform
import sys

import psutil

from app.tools.context import ToolContext
from app.tools.results import ToolResult
from app.tools.system.known_folders import get_known_folder


def get_system_info(ctx: ToolContext) -> ToolResult:
    folders = {}
    for n in ("desktop", "documents", "downloads", "projects"):
        p = get_known_folder(n)
        folders[n] = {"path": str(p), "exists": bool(p and p.exists())}
    return ToolResult.ok(
        "System information collected.",
        os=platform.platform(), machine=platform.machine(), python=sys.version.split()[0],
        cpu_count=psutil.cpu_count(logical=True), memory_total_gb=round(psutil.virtual_memory().total / 1024**3, 1),
        known_folders=folders,
    )


def list_configured_projects(ctx: ToolContext) -> ToolResult:
    rows = []
    for name, path in ctx.project_map().items():
        try:
            resolved = ctx.validator.validate(str(path), kind="dir")
            rows.append({"name": name, "path": str(resolved), "exists": True, "approved": True})
        except Exception as e:  # PathValidationError carries a code
            code = getattr(e, "code", "error")
            rows.append({"name": name, "path": str(path), "exists": code != "not_found",
                         "approved": code not in ("outside_allowed_directories", "blocked_location"), "problem": code})
    return ToolResult.ok(f"{len(rows)} configured project(s).", projects=rows)


def list_installed_applications(ctx: ToolContext, query: str | None = None, limit: int = 50) -> ToolResult:
    rows = ctx.apps.list_apps(query, limit)
    return ToolResult.ok(f"{len(rows)} application(s) listed.", applications=rows, truncated=len(rows) >= limit)


def check_application_installed(ctx: ToolContext, name: str) -> ToolResult:
    from app.tools.applications.launcher import executable_for

    res = ctx.apps.resolve(name)
    if res.entry is None:
        return ToolResult.ok(res.reason, installed=False, candidates=res.candidates,
                             lookup_status=res.code)
    exe = executable_for(res.entry)
    return ToolResult.ok(f"'{res.entry.name}' is installed.", installed=True, name=res.entry.name,
                         source=res.entry.source, launch_kind=res.entry.launch_kind,
                         executable=exe, shortcut_or_id=res.entry.target if not exe else None)
