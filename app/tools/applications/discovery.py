"""Application discovery: config mappings, built-ins, Start Menu shortcuts, Get-StartApps, PATH."""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# Generic synonyms only (no install paths). Keys are normalised user phrases.
ALIASES = {
    "vscode": "visual studio code", "vs code": "visual studio code", "code": "visual studio code",
    "visual studio code": "visual studio code",
    "chrome": "google chrome", "edge": "microsoft edge",
    "explorer": "file explorer", "windows explorer": "file explorer", "files": "file explorer",
    "calc": "calculator", "cmd": "command prompt", "terminal": "windows terminal",
    "task manager": "task manager", "taskmgr": "task manager", "powershell": "windows powershell",
    "word": "word", "excel": "excel", "powerpoint": "powerpoint",
}
# Expected process image names for well-known apps (used to verify launches).
PROCESS_HINTS = {
    "visual studio code": ("code.exe",), "google chrome": ("chrome.exe",), "microsoft edge": ("msedge.exe",),
    "firefox": ("firefox.exe",), "word": ("winword.exe",), "excel": ("excel.exe",),
    "powerpoint": ("powerpnt.exe",), "windows terminal": ("windowsterminal.exe",),
}
_CONSOLE_HOSTS = ("conhost.exe", "windowsterminal.exe", "openconsole.exe")
BUILTINS = {
    "notepad": ("notepad.exe", ("notepad.exe",)),
    "calculator": ("calc.exe", ("calculatorapp.exe", "calculator.exe", "calc.exe", "win32calc.exe")),
    "command prompt": ("cmd.exe", ("cmd.exe", *_CONSOLE_HOSTS)),
    "windows powershell": ("powershell.exe", ("powershell.exe", "pwsh.exe", *_CONSOLE_HOSTS)),
    "task manager": ("taskmgr.exe", ("taskmgr.exe",)),
    "file explorer": ("explorer.exe", ("explorer.exe",)),
}
# Never auto-launched from PATH (even with no arguments).
PATH_DENYLIST = {
    "format", "diskpart", "reg", "regedit", "sc", "net", "net1", "netsh", "bcdedit", "cipher", "takeown",
    "icacls", "cmdkey", "vssadmin", "wmic", "shutdown", "taskkill", "del", "erase", "rd", "rmdir",
    "mshta", "wscript", "cscript", "rundll32", "regsvr32", "msiexec", "schtasks", "powershell_ise", "bitsadmin",
}
SHELL_LIKE = {"cmd", "powershell", "pwsh", "wscript", "cscript", "mshta", "regedit", "rundll32", "bash", "wsl"}


@dataclass(frozen=True)
class AppEntry:
    name: str
    source: str            # configured | builtin | start_menu | start_apps | app_paths | path
    launch_kind: str       # exe | shortcut | appsfolder
    target: str            # exe path, .lnk path or AppUserModelID
    process_names: tuple[str, ...] = ()


@dataclass
class ResolveResult:
    entry: AppEntry | None
    reason: str = ""
    candidates: list[str] = field(default_factory=list)
    code: str = "ok"       # ok | app_not_found | ambiguous_application


def normalize(name: str) -> str:
    s = re.sub(r"[^a-z0-9+#. ]+", " ", name.lower())
    s = re.sub(r"\b(the|app|application|program)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def exe_stem(entry_target: str) -> str:
    return Path(entry_target).stem.lower()


def resolve_shortcut_target(lnk_path: str) -> str | None:
    """Resolve the target of a .lnk using the WScript.Shell COM object (on demand, Windows only)."""
    if sys.platform != "win32":
        return None
    ps = "(New-Object -ComObject WScript.Shell).CreateShortcut($args[0]).TargetPath"
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps, lnk_path],
            capture_output=True, text=True, timeout=15, creationflags=0x08000000,
        )
        target = out.stdout.strip()
        return target or None
    except (OSError, subprocess.SubprocessError):
        return None


class ApplicationIndex:
    def __init__(self, app_mappings: dict[str, dict] | None = None, cache_seconds: int = 300) -> None:
        self._mappings = app_mappings or {}
        self._ttl = cache_seconds
        self._lock = threading.Lock()
        self._entries: dict[str, AppEntry] = {}
        self._built_at = 0.0

    # --------------------------------------------------------------- sources
    @staticmethod
    def _start_menu_dirs() -> list[Path]:
        dirs = []
        for env, sub in (("ProgramData", ""), ("APPDATA", "")):
            base = os.environ.get(env)
            if base:
                dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        return dirs

    def _scan_start_menu(self) -> list[AppEntry]:
        out: list[AppEntry] = []
        for root in self._start_menu_dirs():
            if not root.is_dir():
                continue
            for dirpath, _dirs, files in os.walk(root):
                for f in files:
                    if f.lower().endswith(".lnk"):
                        stem = f[:-4]
                        if re.search(r"uninstall|readme|release notes|documentation|license", stem, re.I):
                            continue
                        out.append(AppEntry(stem, "start_menu", "shortcut", str(Path(dirpath) / f)))
        return out

    @staticmethod
    def _scan_start_apps() -> list[AppEntry]:
        if sys.platform != "win32":
            return []
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-StartApps | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=20, creationflags=0x08000000,
            )
            data = json.loads(res.stdout) if res.stdout.strip() else []
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            log.warning("Get-StartApps failed: %s", exc)
            return []
        if isinstance(data, dict):
            data = [data]
        return [AppEntry(d["Name"], "start_apps", "appsfolder", d["AppID"])
                for d in data if d.get("Name") and d.get("AppID")]
    
    @staticmethod
    def _scan_app_paths() -> list[AppEntry]:
        """Windows 'App Paths' registry keys: installers register apps here even when they add no Start Menu shortcut.
        Read-only registry access (HKLM + HKCU), no admin needed."""
        if sys.platform != "win32":
            return []
        import winreg
        out: list[AppEntry] = []
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                root = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")
            except OSError:
                continue
            with root:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    i += 1
                    stem = Path(sub).stem.lower()
                    if not sub.lower().endswith(".exe") or stem in PATH_DENYLIST or stem in SHELL_LIKE:
                        continue
                    try:
                        with winreg.OpenKey(root, sub) as sk:
                            raw, _ = winreg.QueryValueEx(sk, "")
                    except OSError:
                        continue
                    path = os.path.expandvars(str(raw).strip().strip('"'))
                    if path.lower().endswith(".exe") and Path(path).is_file():
                        out.append(AppEntry(Path(sub).stem, "app_paths", "exe", path, (sub.lower(),)))
        return out

    def _configured_entries(self) -> list[AppEntry]:
        out: list[AppEntry] = []
        for key, cfg in self._mappings.items():
            raw = cfg.get("path") or cfg.get("command")
            if not raw:
                continue
            path = shutil.which(raw) if cfg.get("command") and not cfg.get("path") else raw
            path = os.path.expandvars(path) if path else None
            if not path or not Path(path).exists():
                log.warning("Configured app '%s' points to a missing executable: %s", key, raw)
                continue
            procs = tuple(p.lower() for p in cfg.get("process_names", [])) or (Path(path).name.lower(),)
            out.append(AppEntry(key, "configured", "exe", path, procs))
            for alias in cfg.get("aliases", []):
                out.append(AppEntry(alias, "configured", "exe", path, procs))
        return out

    def _builtin_entries(self) -> list[AppEntry]:
        out = []
        for name, (exe, procs) in BUILTINS.items():
            found = shutil.which(exe)
            if found or sys.platform == "win32":
                out.append(AppEntry(name, "builtin", "exe", found or exe, procs))
        return out

    # ----------------------------------------------------------------- index
    def _build(self) -> dict[str, AppEntry]:
        entries: dict[str, AppEntry] = {}
        ordered = [*self._configured_entries(), *self._builtin_entries(),
                   *self._scan_start_menu(), *self._scan_start_apps(), *self._scan_app_paths()]
        for e in ordered:
            key = ALIASES.get(normalize(e.name), normalize(e.name))
            if key and key not in entries:
                hints = PROCESS_HINTS.get(key, ())
                if hints and not e.process_names:
                    e = AppEntry(e.name, e.source, e.launch_kind, e.target, hints)
                entries[key] = e
        return entries

    def entries(self, refresh: bool = False) -> dict[str, AppEntry]:
        with self._lock:
            if refresh or not self._entries or time.monotonic() - self._built_at > self._ttl:
                self._entries = self._build()
                self._built_at = time.monotonic()
            return self._entries

    # --------------------------------------------------------------- queries
    def list_apps(self, query: str | None = None, limit: int = 50, refresh: bool = False) -> list[dict]:
        q = normalize(query) if query else ""
        rows = [
            {"name": e.name, "source": e.source, "launch_kind": e.launch_kind}
            for key, e in sorted(self.entries(refresh).items())
            if not q or q in key
        ]
        return rows[:limit]

    def resolve(self, name: str) -> ResolveResult:
        norm = normalize(name)
        if not norm:
            return ResolveResult(None, "Application name is empty.", code="app_not_found")
        key = ALIASES.get(norm, norm)
        entries = self.entries()
        if key in entries:
            return ResolveResult(entries[key])

        subs = [k for k in entries if key in k or (len(k) > 3 and k in key)]
        if len(subs) == 1:
            return ResolveResult(entries[subs[0]])
        if len(subs) > 1:
            names = sorted(entries[k].name for k in subs)[:10]
            return ResolveResult(None, f"'{name}' matches several applications: {', '.join(names)}.",
                                 names, "ambiguous_application")

        close = difflib.get_close_matches(key, list(entries), n=3, cutoff=0.75)
        path_hit = self._resolve_on_path(norm)
        if path_hit:
            return ResolveResult(path_hit)
        hint = f" Did you mean: {', '.join(entries[c].name for c in close)}?" if close else ""
        return ResolveResult(None, f"No installed application matching '{name}' was found.{hint}",
                             [entries[c].name for c in close], "app_not_found")

    @staticmethod
    def _resolve_on_path(norm: str) -> AppEntry | None:
        if not re.fullmatch(r"[a-z0-9._+-]+", norm) or norm in PATH_DENYLIST:
            return None
        found = shutil.which(norm)
        if not found or not found.lower().endswith(".exe"):
            return None
        if Path(found).stem.lower() in PATH_DENYLIST:
            return None
        return AppEntry(Path(found).stem, "path", "exe", found, (Path(found).name.lower(),))
