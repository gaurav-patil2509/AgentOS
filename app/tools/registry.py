"""Tool registry: LangChain structured tools + permission level + uniform execution wrapper."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from app.security.permissions import Decision, PermissionLevel, PermissionManager
from app.tools.applications.launcher import launch_application
from app.tools.applications.processes import list_running_applications as _list_running
from app.tools.context import ToolContext
from app.tools.files import files as F
from app.tools.files import reader as R
from app.tools.files import writer as W
from app.tools.folders import folders as D
from app.tools.results import ToolResult
from app.tools.system import system_info as S
from app.tools.applications import window_control as WC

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

class WindowListArgs(BaseModel):
    name_filter: str | None = Field(default=None, description="Optional application name or part of a window title, e.g. 'chrome'.")
    limit: int = Field(default=50, ge=1, le=100)


class WindowTargetArgs(BaseModel):
    name: str | None = Field(default=None, description="Application name or part of a window title, e.g. 'VS Code', 'Chrome', 'Notepad'.")
    window_id: int | None = Field(default=None, description="Exact window_id from list_windows. Use it when several windows match.")


class CloseArgs(WindowTargetArgs):
    close_all: bool = Field(default=False, description="Close ALL matching windows of the SAME application. "
                            "Only when the user clearly wants every window closed.")
    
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


class ListDirArgs(BaseModel):
    path: str = Field(description="Folder: known name ('desktop'), configured project name, or absolute path.")
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, description="Skip this many entries (pagination; use next_offset).")


class SearchFilesArgs(BaseModel):
    root: str = Field(description="Folder to search in (project name, known folder or absolute path). Searches recursively.")
    name: str | None = Field(default=None, description="File-name substring, or a glob such as 'test_*.py'. Case-insensitive.")
    extension: str | None = Field(default=None, description="Extension filter, e.g. 'py'.")
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    max_depth: int = Field(default=8, ge=0, le=12)


class SearchContentArgs(BaseModel):
    root: str = Field(description="Folder to search in (project name, known folder or absolute path).")
    query: str = Field(description="Text to look for (literal unless regex=true), e.g. 'mqtt.publish' or 'TODO'.")
    extension: str | None = Field(default=None, description="Only search files with this extension, e.g. 'py'.")
    regex: bool = False
    case_sensitive: bool = False
    limit: int = Field(default=30, ge=1, le=100)
    max_depth: int = Field(default=8, ge=0, le=12)


class ReadFileArgs(BaseModel):
    path: str = Field(description="Absolute path of the file to read.")
    start_line: int = Field(default=1, ge=1, description="First line to return (1-based). Use next_start_line to continue.")
    max_lines: int = Field(default=200, ge=1, le=400)


class TreeArgs(BaseModel):
    root: str = Field(description="Project/folder name or absolute path.")
    max_depth: int = Field(default=3, ge=1, le=6)
    max_entries: int = Field(default=150, ge=10, le=400)


class CreateFileArgs(BaseModel):
    path: str = Field(description="Absolute path of the NEW file (parent folder must exist; must not already exist).")
    content: str = Field(default="", description="Initial text content.")


class WriteFileArgs(BaseModel):
    path: str = Field(description="Absolute path of an EXISTING file.")
    content: str = Field(description="Text to write.")
    mode: str = Field(default="overwrite", description="'overwrite' replaces the whole file; 'append' adds to the end.")


class RenameArgs(BaseModel):
    path: str = Field(description="Absolute path of the existing file or folder.")
    new_name: str = Field(description="New plain name only (no folders), e.g. 'notes_old.txt'.")


class SrcDstArgs(BaseModel):
    source: str = Field(description="Absolute path of the existing file or folder.")
    destination: str = Field(description="Absolute FULL target path including the new name (it must not exist yet).")


class DeleteArgs(BaseModel):
    path: str = Field(description="Absolute path of the file/folder to delete (goes to the Recycle Bin).")
    recursive: bool = Field(default=False, description="Required to delete a non-empty folder.")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    level: PermissionLevel
    description: str
    args_schema: type[BaseModel]
    func: Callable[..., ToolResult]
    force_approval: bool = False   # ask the human even if auto-approve would allow this level
    preview: Callable[..., str] | None = None   # dry run: tells the human EXACTLY what approval would do


class ToolRegistry:
    def __init__(self, ctx: ToolContext, permissions: PermissionManager) -> None:
        self.ctx = ctx
        self.permissions = permissions
        L1, L2, L3 = PermissionLevel.READ, PermissionLevel.APPLICATION_CONTROL, PermissionLevel.WRITE
        timeout = ctx.settings.launch_verify_timeout_seconds
        self.specs: dict[str, ToolSpec] = {s.name: s for s in [
            ToolSpec("get_system_info", L1, "Basic Windows/system information and known folder locations.", NoArgs,
                     lambda: S.get_system_info(ctx)),
            ToolSpec("list_installed_applications", L1, "List discoverable installed applications (optionally filtered).",
                     ListAppsArgs, lambda query=None, limit=50: S.list_installed_applications(ctx, query, limit)),
            ToolSpec("check_application_installed", L1, "Check whether a named application is installed and where its executable is.",
                     AppNameArgs, lambda name: S.check_application_installed(ctx, name)),
            ToolSpec("list_running_applications", L1, "List background PROCESS names and counts only. For what the user "
                     "sees as open/running applications use list_windows instead.",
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
                        # ---- Milestone 3: windows / running applications ----
            ToolSpec("list_windows", L1, "List the open application windows (title, application, minimized/foreground, window_id), "
                     "topmost first. Use for 'what is running/open'.", WindowListArgs,
                     lambda name_filter=None, limit=50: WC.list_windows(ctx, name_filter, limit)),
            ToolSpec("get_application_status", L1, "Is an application installed and/or running? Returns its launch target and open windows.",
                     AppNameArgs, lambda name: WC.application_status(ctx, name)),
            ToolSpec("focus_window", L2, "Bring an open window to the foreground (restores it if minimized) and verify it is active.",
                     WindowTargetArgs, lambda name=None, window_id=None: WC.focus_window(ctx, name, window_id)),
            ToolSpec("close_application", L2, "Politely close an application's window(s), like clicking X. NEVER force-kills; the "
                     "app may refuse (e.g. unsaved work). ALWAYS asks the user first.", CloseArgs,
                     lambda name=None, window_id=None, close_all=False: WC.close_application(ctx, name, window_id, close_all),
                     force_approval=True,
                     preview=lambda name=None, window_id=None, close_all=False: WC.preview_close(ctx, name, window_id, close_all)),
            # ---- Milestone 2: filesystem read (level 1) ----
            ToolSpec("list_directory", L1, "List a folder's contents (folders first, paginated).", ListDirArgs,
                     lambda path, limit=50, offset=0: R.list_directory(ctx, path, limit, offset)),
            ToolSpec("search_files", L1, "Recursively find files by name/glob and/or extension (paginated).", SearchFilesArgs,
                     lambda root, name=None, extension=None, limit=50, offset=0, max_depth=8: R.search_files(ctx, root, name, extension, limit, offset, max_depth)),
            ToolSpec("search_file_content", L1, "Search INSIDE text files for a string/regex; returns file, line number and text.",
                     SearchContentArgs, lambda root, query, extension=None, regex=False, case_sensitive=False, limit=30, max_depth=8:
                     R.search_file_content(ctx, root, query, extension, regex, case_sensitive, limit, max_depth)),
            ToolSpec("read_file", L1, "Read a text file in line-numbered pages (never the whole huge file).", ReadFileArgs,
                     lambda path, start_line=1, max_lines=200: R.read_file(ctx, path, start_line, max_lines)),
            ToolSpec("get_file_metadata", L1, "Size, dates, type and read-only flag of a file or folder.", PathArgs,
                     lambda path: R.get_file_metadata(ctx, path)),
            ToolSpec("project_tree", L1, "Indented folder tree + key files + file-type counts, to explain a project's structure.",
                     TreeArgs, lambda root, max_depth=3, max_entries=150: R.project_tree(ctx, root, max_depth, max_entries)),
            # ---- Milestone 2: filesystem write (level 3, approval) ----
            ToolSpec("create_directory", L3, "Create a new folder (parents are created as needed).", PathArgs,
                     lambda path: W.create_directory(ctx, path)),
            ToolSpec("create_file", L3, "Create a NEW text file with content. Never overwrites.", CreateFileArgs,
                     lambda path, content="": W.create_file(ctx, path, content)),
            ToolSpec("write_file", L3, "Overwrite or append text to an EXISTING file.", WriteFileArgs,
                     lambda path, content, mode="overwrite": W.write_file(ctx, path, content, mode)),
            ToolSpec("rename_file", L3, "Rename a file or folder (same location, new name).", RenameArgs,
                     lambda path, new_name: W.rename_file(ctx, path, new_name)),
            ToolSpec("move_file", L3, "Move a file or folder to a new full path (must not exist).", SrcDstArgs,
                     lambda source, destination: W.move_file(ctx, source, destination)),
            ToolSpec("copy_file", L3, "Copy a file or folder to a new full path (must not exist).", SrcDstArgs,
                     lambda source, destination: W.copy_file(ctx, source, destination)),
            ToolSpec("delete_file", L3, "Move a file/folder to the Recycle Bin. ALWAYS needs explicit user approval.", DeleteArgs,
                     lambda path, recursive=False: W.delete_file(ctx, path, recursive), force_approval=True),
        ]}
        self.tools: list[BaseTool] = [self._build(s) for s in self.specs.values()]

    def _build(self, spec: ToolSpec) -> BaseTool:
        def run(**kwargs: Any) -> str:
            # Defence in depth. REQUIRE_APPROVAL is enforced by the graph (human_approval node) before this runs.
            decision = self.permissions.evaluate(spec.name, spec.level, spec.force_approval)
            if decision.decision is Decision.DENY:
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
    def preview(self, tool_name: str, args: dict[str, Any]) -> str | None:
        """Human-readable dry run for the approval request. Must never break the approval flow."""
        spec = self.specs.get(tool_name)
        if spec is None or spec.preview is None:
            return None
        try:
            return spec.preview(**spec.args_schema.model_validate(args).model_dump())
        except Exception:
            log.exception("Preview for %s failed", tool_name)
            return None

    def describe(self) -> list[dict]:
        return [{"name": s.name, "permission_level": int(s.level), "level_name": s.level.name,
                 "approval": self.permissions.evaluate(s.name, s.level, s.force_approval).decision.value,
                 "description": s.description, "parameters": s.args_schema.model_json_schema().get("properties", {})}
                for s in self.specs.values()]
