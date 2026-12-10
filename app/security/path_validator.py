"""Path validation: allowlist + blocklist, resolved through symlinks/junctions."""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Literal

Kind = Literal["dir", "file", "any"]

# Sequences of path segments (lower-case, '/'-joined) that are never accessible.
DEFAULT_BLOCKED_SEGMENTS = (
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker",
    "appdata/roaming/microsoft/credentials", "appdata/local/microsoft/credentials",
    "appdata/roaming/microsoft/protect", "appdata/local/microsoft/vault",
    "appdata/local/google/chrome/user data", "appdata/local/microsoft/edge/user data",
    "appdata/local/bravesoftware", "appdata/roaming/mozilla/firefox",
    "appdata/roaming/opera software", "$recycle.bin", "system volume information",
)
DEFAULT_BLOCKED_FILE_PATTERNS = (
    ".env", ".env.*", "*.env", "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.pem", "*.pfx", "*.p12",
    "*.key", "*.ppk", "*.kdbx", ".git-credentials", ".npmrc", ".pypirc", ".netrc",
    "credentials", "credentials.*", "secrets.*", "*.secret", "known_hosts",
)
# Files of these types may never be CREATED/RENAMED-TO by the agent (they would be runnable code on Windows).
WRITE_BLOCKED_EXTENSIONS = {
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".jse", ".wsf", ".wsh", ".msi", ".msp",
    ".scr", ".lnk", ".pif", ".hta", ".reg", ".cpl", ".dll", ".url", ".appx", ".msix",
}
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class PathValidationError(Exception):
    def __init__(self, code: str, message: str, path: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def _norm(p: str | Path) -> str:
    return os.path.normcase(str(p))


def _is_within(child: str | Path, root: str | Path) -> bool:
    c, r = _norm(child), _norm(root)
    r_prefix = r.rstrip(os.sep) + os.sep
    return c == r or c.startswith(r_prefix)


class PathValidator:
    def __init__(self, allowed_roots: list[Path], extra_blocked_patterns: list[str] | None = None) -> None:
        self.allowed_roots: list[Path] = [self._resolve_root(p) for p in allowed_roots]
        self.extra_patterns = [p.lower() for p in (extra_blocked_patterns or [])]
        sysroot = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
        self.system_dirs: list[Path] = [Path(sysroot)] if sysroot else []

    @staticmethod
    def _resolve_root(p: Path) -> Path:
        try:
            return Path(os.path.expandvars(os.path.expanduser(str(p)))).resolve()
        except OSError:
            return Path(p)

    # ---------------------------------------------------------------- public
    def validate(self, raw: str, kind: Kind = "any", must_exist: bool = True) -> Path:
        if raw is None or not str(raw).strip():
            raise PathValidationError("empty_path", "Path is empty.")
        text = os.path.expandvars(os.path.expanduser(str(raw).strip().strip('"')))
        if "\x00" in text:
            raise PathValidationError("invalid_path", "Path contains a NUL character.", raw)
        if text.startswith(("\\\\", "//")):
            raise PathValidationError(
                "unc_path_blocked", "Network (UNC) and device paths are not allowed.", raw
            )
        if os.name == "nt" and ":" in text[2:]:
            raise PathValidationError("invalid_path", "Alternate data streams are not allowed.", raw)
        if not os.path.isabs(text):
            raise PathValidationError(
                "relative_path", "Path must be absolute (relative paths are ambiguous).", raw
            )
        try:
            resolved = Path(text).resolve()  # resolves '..', symlinks and junctions
        except (OSError, RuntimeError) as exc:
            raise PathValidationError("invalid_path", f"Cannot resolve path: {exc}", raw) from exc

        if os.name == "nt":
            for part in resolved.parts[1:]:
                if part.split(".")[0].upper() in _WINDOWS_RESERVED:
                    raise PathValidationError("invalid_path", "Reserved device name in path.", raw)

        self._check_blocked(resolved, raw)
        if not any(_is_within(resolved, root) for root in self.allowed_roots):
            raise PathValidationError(
                "outside_allowed_directories",
                "Path is outside the allowed directories. Allowed: "
                + ", ".join(str(r) for r in self.allowed_roots),
                raw,
            )
        if must_exist:
            if not resolved.exists():
                raise PathValidationError("not_found", f"Path does not exist: {resolved}", raw)
            if kind == "dir" and not resolved.is_dir():
                raise PathValidationError("not_a_directory", f"Not a directory: {resolved}", raw)
            if kind == "file" and not resolved.is_file():
                raise PathValidationError("not_a_file", f"Not a file: {resolved}", raw)
        return resolved

    # ----------------------------------------------------- Milestone 2: write-side checks
    def is_root(self, path: Path) -> bool:
        return any(_norm(path) == _norm(r) for r in self.allowed_roots)

    def is_blocked(self, path: Path) -> bool:
        """True if a (directory) path sits in a blocked location. Used to prune searches/copies."""
        try:
            self._check_blocked(path, str(path))
            return False
        except PathValidationError:
            return True

    def validate_modifiable(self, raw: str, kind: Kind = "any") -> Path:
        """An EXISTING path that may be renamed/moved/copied/deleted/overwritten."""
        p = self.validate(raw, kind=kind)
        if self.is_root(p):
            raise PathValidationError("protected_root", "Approved root directories themselves cannot be modified.", raw)
        if ".git" in (part.lower() for part in p.parts):
            raise PathValidationError("blocked_location", "Changing anything inside a .git directory is blocked.", raw)
        return p

    def validate_write_target(self, raw: str, *, must_not_exist: bool = True, require_parent: bool = True) -> Path:
        """A path the agent wants to CREATE (new file/dir, rename or move destination)."""
        p = self.validate(raw, kind="any", must_exist=False)
        if self.is_root(p):
            raise PathValidationError("protected_root", "Approved root directories themselves cannot be modified.", raw)
        if ".git" in (part.lower() for part in p.parts):
            raise PathValidationError("blocked_location", "Writing inside a .git directory is blocked.", raw)
        if p.suffix.lower() in WRITE_BLOCKED_EXTENSIONS:
            raise PathValidationError(
                "executable_blocked", f"Creating '{p.suffix}' files is blocked (they could be executed by Windows).", raw)
        if require_parent and not p.parent.is_dir():
            raise PathValidationError(
                "parent_not_found", f"Parent folder does not exist: {p.parent}. Create it first.", raw)
        if must_not_exist and p.exists():
            raise PathValidationError("already_exists", f"Already exists: {p}. Existing items are never overwritten here.", raw)
        return p

    def is_blocked_name(self, name: str) -> bool:
        n = name.lower()
        return any(fnmatch.fnmatch(n, pat) for pat in (*DEFAULT_BLOCKED_FILE_PATTERNS, *self.extra_patterns))

    def describe(self) -> dict:
        return {
            "allowed_directories": [{"path": str(p), "exists": p.exists()} for p in self.allowed_roots],
            "blocked_path_segments": list(DEFAULT_BLOCKED_SEGMENTS),
            "blocked_file_patterns": [*DEFAULT_BLOCKED_FILE_PATTERNS, *self.extra_patterns],
            "blocked_system_directories": [str(p) for p in self.system_dirs],
        }

    # --------------------------------------------------------------- private
    def _check_blocked(self, resolved: Path, raw: str) -> None:
        slashed = "/" + "/".join(p.lower().rstrip("\\/") for p in resolved.parts[1:]) + "/"
        for seg in DEFAULT_BLOCKED_SEGMENTS:
            if f"/{seg}/" in slashed:
                raise PathValidationError("blocked_location", f"Access to '{seg}' locations is blocked.", raw)
        for sysdir in self.system_dirs:
            if _is_within(resolved, sysdir):
                raise PathValidationError("blocked_location", "Windows system directories are blocked.", raw)
        if self.is_blocked_name(resolved.name):
            raise PathValidationError(
                "blocked_location", "This file name matches a protected secrets/credentials pattern.", raw
            )
