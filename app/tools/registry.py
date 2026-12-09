"""Tool registry: LangChain structured tools + permission level + uniform execution wrapper."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from app.security.permissions import PermissionLevel, PermissionManager
from app.tools.applications.launcher import launch_application
from app.tools.applications.processes import list_running_applications as _list_running
from app.tools.context import ToolContext
from app.tools.files import files as F
from app.tools.folders import folders as D
from app.tools.results import ToolResult
from app.tools.system import system_info as S

log = logging.getLogger("app.tools")


class NoArgs(BaseModel):
    pass


class AppNameArgs(BaseModel):
    name: str = Field(description="Application name as the user said it, e.g. 'VS Code', 'Notepad', 'Chrome'.")


class ListAppsArgs(BaseModel):
    query: str | None = Field(default=None, description="Optional substring filter on application names.")
    limit: int = Field(default=50, ge=1, le=200)


class RunningArgs(BaseModel):
    name_filter: str | None = Field(default=None, description="Optional substring of a process name, e.g. 'code'.")


class FolderTargetArgs(BaseModel):
    target: str = Field(description="One of: 'desktop', 'documents', 'downloads', 'projects', a configured project "
                        "name (e.g. 'VisionOccupancy'), a folder name, or an absolute path.")


class FolderNameArgs(BaseModel):
    name: str = Field(description="Folder name to locate (known folder, configured project, or folder name).")


class PathArgs(BaseModel):
    path: str = Field(description="Absolute path.")


class OpenWithArgs(BaseModel):
    path: str = Field(description="Absolute path of an existing file.")
    application: str = Field(description="Application to open it with, e.g. 'VS Code'.")


class ListProjectFilesArgs(BaseModel):
    project: str = Field(description="Configured project name, known folder, or absolute folder path.")
    extension: str | None = Field(default=None, description="File extension filter, e.g. 'py' or '.py'.")
    name_contains: str | None = Field(default=None, description="Case-insensitive substring of the file name.")
    limit: int = Field(default=25, ge=1, le=100)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    level: PermissionLevel
    description: str
    args_schema: type[BaseModel]
    func: Callable[..., ToolResult]


class ToolRegistry:
    def __init__(self, ctx: ToolContext, permissions: PermissionManager) -> None:
        self.ctx = ctx
        self.permissions = permissions
        L1, L2 = PermissionLevel.READ, PermissionLevel.APPLICATION_CONTROL
        timeout = ctx.settings.launch_verify_timeout_seconds
        self.specs: dict[str, ToolSpec] = {s.name: s for s in [
            ToolSpec("get_system_info", L1, "Basic Windows/system information and known folder locations.", NoArgs,
                     lambda: S.get_system_info(ctx)),
            ToolSpec("list_installed_applications", L1, "List discoverable installed applications (optionally filtered).",
                     ListAppsArgs, lambda query=None, limit=50: S.list_installed_applications(ctx, query, limit)),
            ToolSpec("check_application_installed", L1, "Check whether a named application is installed and where its executable is.",
                     AppNameArgs, lambda name: S.check_application_installed(ctx, name)),
            ToolSpec("list_running_applications", L1, "List running processes grouped by name (names/counts only).",
                     RunningArgs, lambda name_filter=None: ToolResult.ok("Running processes listed.", processes=_list_running(name_filter))),
            ToolSpec("list_configured_projects", L1, "List configured project folders and whether each exists and is approved.",
                     NoArgs, lambda: S.list_configured_projects(ctx)),
            ToolSpec("find_folder_by_name", L1, "Find approved folders by name (known folders, projects, bounded search).",
                     FolderNameArgs, lambda name: ToolResult.ok("Search complete.", candidates=[str(p) for p in D.find_folder_by_name(ctx, name)])),
            ToolSpec("validate_folder_path", L1, "Check that a path is an existing folder inside the approved directories.",
                     PathArgs, lambda path: D.validate_folder_path(ctx, path)),
            ToolSpec("validate_file_path", L1, "Check that a path is an existing file inside the approved directories.",
                     PathArgs, lambda path: F.validate_file_path(ctx, path)),
            ToolSpec("list_project_files", L1, "List files of a project/folder (bounded, read-only) to choose a file to open. "
                     "Returns relative paths; combine with the project root.", ListProjectFilesArgs,
                     lambda project, extension=None, name_contains=None, limit=25: F.list_project_files(ctx, project, extension, name_contains, limit)),
            ToolSpec("open_application", L2, "Launch an installed application by name and verify it started.",
                     AppNameArgs, lambda name: launch_application(ctx.apps, name, timeout)),
            ToolSpec("open_folder_in_explorer", L2, "Open a folder in Windows File Explorer and verify the window appeared.",
                     FolderTargetArgs, lambda target: D.open_folder_in_explorer(ctx, target)),
            ToolSpec("open_folder_in_vscode", L2, "Open a folder/project in VS Code and verify the window appeared.",
                     FolderTargetArgs, lambda target: D.open_folder_in_vscode(ctx, target)),
            ToolSpec("open_file", L2, "Open an existing approved file with its default Windows application.",
                     PathArgs, lambda path: F.open_file(ctx, path)),
            ToolSpec("open_file_with_application", L2, "Open an existing approved file with a specific application.",
                     OpenWithArgs, lambda path, application: F.open_file_with_application(ctx, path, application)),
        ]}
        self.tools: list[BaseTool] = [self._build(s) for s in self.specs.values()]

    def _build(self, spec: ToolSpec) -> BaseTool:
        def run(**kwargs: Any) -> str:
            decision = self.permissions.evaluate(spec.name, spec.level)  # defence in depth (graph checks too)
            if not decision.allowed:
                return ToolResult.fail("permission_denied", decision.reason).to_json()
            try:
                result = spec.func(**kwargs)
            except Exception as exc:  # never let a tool crash the graph
                log.exception("Tool %s crashed", spec.name)
                result = ToolResult.fail("tool_error", f"{type(exc).__name__}: {exc}")
            log.info("tool=%s args=%s -> success=%s verified=%s status=%s", spec.name, kwargs,
                     result.success, result.verified, result.status)
            return result.to_json()

        return StructuredTool.from_function(func=run, name=spec.name, description=spec.description,
                                            args_schema=spec.args_schema)

    def describe(self) -> list[dict]:
        return [{"name": s.name, "permission_level": int(s.level), "level_name": s.level.name,
                 "description": s.description, "parameters": s.args_schema.model_json_schema().get("properties", {})}
                for s in self.specs.values()]
