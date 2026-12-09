import pytest

from app.tools.applications.discovery import ApplicationIndex, normalize


@pytest.fixture
def start_menu(tmp_path, monkeypatch):
    root = tmp_path / "Start Menu"
    (root / "Visual Studio Code").mkdir(parents=True)
    for rel in ("Visual Studio Code/Visual Studio Code.lnk", "Google Chrome.lnk", "Notepad++.lnk",
                "Adobe Reader.lnk", "Adobe Photoshop.lnk", "Uninstall Foo.lnk"):
        (root / rel).write_text("")
    monkeypatch.setattr(ApplicationIndex, "_start_menu_dirs", staticmethod(lambda: [root]))
    monkeypatch.setattr(ApplicationIndex, "_scan_start_apps", staticmethod(lambda: []))
    return root


def test_normalize():
    assert normalize("  The VS  Code App ") == "vs code"


def test_aliases_resolve_to_shortcut(start_menu):
    idx = ApplicationIndex()
    for q in ("vs code", "VSCode", "code", "Visual Studio Code"):
        r = idx.resolve(q)
        assert r.entry and r.entry.name == "Visual Studio Code" and r.entry.launch_kind == "shortcut"
    assert idx.resolve("chrome").entry.name == "Google Chrome"
    assert "code.exe" in idx.resolve("vscode").entry.process_names


def test_uninstall_shortcuts_are_skipped(start_menu):
    assert not ApplicationIndex().list_apps("uninstall")


def test_ambiguous_substring(start_menu):
    r = ApplicationIndex().resolve("adobe")
    assert r.entry is None and r.code == "ambiguous_application" and len(r.candidates) == 2


def test_not_found_has_helpful_message(start_menu):
    r = ApplicationIndex().resolve("zzqx totally missing")
    assert r.entry is None and r.code == "app_not_found" and "No installed application" in r.reason


def test_configured_mapping_wins(start_menu, tmp_path):
    exe = tmp_path / "MyCode.exe"
    exe.write_text("")
    idx = ApplicationIndex({"vscode": {"path": str(exe), "process_names": ["MyCode.exe"]}})
    e = idx.resolve("vs code").entry
    assert e.source == "configured" and e.target == str(exe) and e.process_names == ("mycode.exe",)


def test_missing_configured_path_is_ignored(start_menu):
    idx = ApplicationIndex({"ghost": {"path": "/definitely/missing.exe"}})
    assert idx.resolve("ghost").entry is None


def test_dangerous_path_tools_not_launchable(start_menu, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: f"C:/Windows/System32/{n}.exe")
    assert ApplicationIndex().resolve("diskpart").entry is None
    assert ApplicationIndex().resolve("git").entry.source == "path"
