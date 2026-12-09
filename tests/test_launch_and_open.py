"""Windows behaviour is MOCKED here (this proves our logic, NOT real launching - see README manual tests)."""
import os
import subprocess
from pathlib import Path

import pytest

from app.tools.applications import launcher, windows
from app.tools.applications.discovery import AppEntry, ApplicationIndex
from app.tools.applications.windows import WindowInfo
from app.tools.files import files as F
from app.tools.folders import folders as D


@pytest.fixture
def fake_windows(monkeypatch):
    state = {"procs": {}, "windows": [], "started": [], "popen": []}
    monkeypatch.setattr(windows, "is_windows", lambda: True)
    monkeypatch.setattr(windows, "list_visible_windows", lambda: list(state["windows"]))
    monkeypatch.setattr(launcher, "snapshot_processes", lambda: dict(state["procs"]))
    monkeypatch.setattr(os, "startfile", lambda p, *a, **k: state["started"].append(p), raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **k: state["popen"].append(cmd) or object())
    return state


def index_with(monkeypatch, entry: AppEntry):
    idx = ApplicationIndex()
    monkeypatch.setattr(idx, "entries", lambda refresh=False: {entry.name.lower(): entry})
    return idx


def test_launch_verified_by_new_process(monkeypatch, fake_windows):
    e = AppEntry("Notepad", "builtin", "exe", "notepad.exe", ("notepad.exe",))
    idx = index_with(monkeypatch, e)
    orig = os.startfile
    monkeypatch.setattr(os, "startfile", lambda p: (orig(p), fake_windows["procs"].update({99: ("notepad.exe", 9e12)})), raising=False)
    r = launcher.launch_application(idx, "notepad", 0.5)
    assert r.success and r.verified and r.status == "verified"
    assert fake_windows["started"] == ["notepad.exe"]


def test_launch_not_verified_is_reported_honestly(monkeypatch, fake_windows):
    e = AppEntry("Notepad", "builtin", "exe", "notepad.exe", ("notepad.exe",))
    r = launcher.launch_application(index_with(monkeypatch, e), "notepad", 0.1)
    assert r.success and not r.verified and r.status == "dispatched_unverified"
    assert "NOT" in r.message


def test_launch_unknown_app(monkeypatch, fake_windows):
    e = AppEntry("Notepad", "builtin", "exe", "notepad.exe", ("notepad.exe",))
    r = launcher.launch_application(index_with(monkeypatch, e), "no such app", 0.1)
    assert not r.success and r.error_code == "app_not_found" and not fake_windows["started"]


def test_launch_os_error(monkeypatch, fake_windows):
    e = AppEntry("Notepad", "builtin", "exe", "notepad.exe", ("notepad.exe",))
    def boom(p): raise OSError("denied")
    monkeypatch.setattr(os, "startfile", boom, raising=False)
    r = launcher.launch_application(index_with(monkeypatch, e), "notepad", 0.1)
    assert not r.success and r.error_code == "launch_failed"


def test_non_windows_is_refused(monkeypatch):
    monkeypatch.setattr(windows, "is_windows", lambda: False)
    assert launcher.launch_application(ApplicationIndex(), "notepad").error_code == "unsupported_platform"


# ---------------------------------------------------------------- folders
def test_resolve_folder_cases(ctx, tree):
    allowed, outside = tree
    assert D.resolve_folder(ctx, "Proj").path == (allowed / "proj").resolve()           # configured project
    assert D.resolve_folder(ctx, "proj").path == (allowed / "proj").resolve()           # case-insensitive
    assert D.resolve_folder(ctx, str(allowed / "other")).path == (allowed / "other").resolve()
    assert D.resolve_folder(ctx, "other").path == (allowed / "other").resolve()         # bounded name search
    assert D.resolve_folder(ctx, "ghost").code == "folder_not_found"
    assert D.resolve_folder(ctx, str(outside)).code == "outside_allowed_directories"
    assert D.resolve_folder(ctx, str(allowed / "missing")).code == "not_found"


def test_resolve_folder_ambiguous(ctx, tree):
    allowed, _ = tree
    (allowed / "x" / "dup").mkdir(parents=True)
    (allowed / "y" / "dup").mkdir(parents=True)
    r = D.resolve_folder(ctx, "dup")
    assert r.code == "ambiguous_folder" and len(r.candidates) == 2


def test_open_folder_explorer_verified(ctx, tree, fake_windows):
    allowed, _ = tree
    fake_windows["windows"] = [WindowInfo(1, "proj - File Explorer", "CabinetWClass", 5)]
    r = D.open_folder_in_explorer(ctx, "Proj")
    assert r.verified and fake_windows["popen"][0][0] == "explorer.exe"


def test_open_folder_explorer_unverified(ctx, fake_windows):
    r = D.open_folder_in_explorer(ctx, "Proj")
    assert r.success and not r.verified and r.status == "dispatched_unverified"


def test_open_folder_missing_and_outside_never_spawn(ctx, tree, fake_windows):
    assert D.open_folder_in_explorer(ctx, "ghost").error_code == "folder_not_found"
    assert D.open_folder_in_explorer(ctx, str(tree[1])).error_code == "outside_allowed_directories"
    assert not fake_windows["popen"]


def test_open_folder_in_vscode(ctx, tree, fake_windows, monkeypatch, tmp_path):
    exe = tmp_path / "Code.exe"; exe.write_text("")
    monkeypatch.setattr(D, "find_vscode_executable", lambda c: str(exe))
    fake_windows["windows"] = [WindowInfo(2, "a.py - proj - Visual Studio Code", "Chrome_WidgetWin_1", 7)]
    r = D.open_folder_in_vscode(ctx, "Proj")
    assert r.verified and fake_windows["popen"][0] == [str(exe), str((tree[0] / "proj").resolve())]


def test_open_folder_in_vscode_not_installed(ctx, fake_windows, monkeypatch):
    monkeypatch.setattr(D, "find_vscode_executable", lambda c: None)
    assert D.open_folder_in_vscode(ctx, "Proj").error_code == "app_not_found"


# ------------------------------------------------------------------ files
def test_open_file_default_app(ctx, tree, fake_windows):
    allowed, _ = tree
    fake_windows["windows"] = [WindowInfo(3, "notes - Notepad", "Notepad", 8)]
    r = F.open_file(ctx, str(allowed / "other" / "notes.txt"))
    assert r.verified and fake_windows["started"] == [str((allowed / "other" / "notes.txt").resolve())]


def test_open_file_rejections(ctx, tree, fake_windows):
    allowed, outside = tree
    assert F.open_file(ctx, str(outside / "secret.txt")).error_code == "outside_allowed_directories"
    assert F.open_file(ctx, str(allowed / "nope.txt")).error_code == "not_found"
    assert F.open_file(ctx, str(allowed / "proj")).error_code == "not_a_file"
    assert F.open_file(ctx, str(allowed / "proj" / ".env")).error_code == "blocked_location"
    (allowed / "proj" / "run.bat").write_text("echo hi")
    assert F.open_file(ctx, str(allowed / "proj" / "run.bat")).error_code == "executable_blocked"
    assert not fake_windows["started"]


def test_open_file_with_application(ctx, tree, fake_windows, monkeypatch, tmp_path):
    allowed, _ = tree
    exe = tmp_path / "Code.exe"; exe.write_text("")
    entry = AppEntry("Visual Studio Code", "configured", "exe", str(exe), ("code.exe",))
    monkeypatch.setattr(ctx.apps, "entries", lambda refresh=False: {"visual studio code": entry})
    fake_windows["windows"] = [WindowInfo(4, "a.py - proj - Visual Studio Code", "x", 9)]
    r = F.open_file_with_application(ctx, str(allowed / "proj" / "a.py"), "vs code")
    assert r.verified and fake_windows["popen"][0][0] == str(exe)


def test_open_file_with_shell_app_blocked(ctx, tree, fake_windows, monkeypatch):
    entry = AppEntry("Command Prompt", "builtin", "exe", "cmd.exe", ("cmd.exe",))
    monkeypatch.setattr(ctx.apps, "entries", lambda refresh=False: {"command prompt": entry})
    r = F.open_file_with_application(ctx, str(tree[0] / "proj" / "a.py"), "cmd")
    assert r.error_code == "application_blocked" and not fake_windows["popen"]


def test_list_project_files(ctx, tree):
    r = F.list_project_files(ctx, "Proj", extension="py")
    assert r.data["files"] == ["a.py", "b.py", os.path.join("sub", "c.py")] and r.data["total_matches"] == 3
    assert F.list_project_files(ctx, "Proj", extension=".py", limit=1).data["truncated"] is True
    assert F.list_project_files(ctx, "Proj", name_contains="readme").data["files"] == ["README.md"]
    assert ".env" not in F.list_project_files(ctx, "Proj").data["files"]       # secrets never listed
    assert F.list_project_files(ctx, "nope").error_code == "folder_not_found"
