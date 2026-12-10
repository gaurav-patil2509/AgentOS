"""Shared filesystem helpers: link detection, binary sniffing, secret redaction, bounded directory walking."""
from __future__ import annotations

import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from app.security.path_validator import PathValidator
from app.tools.folders.folders import NOISE_DIRS

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".pdf", ".zip", ".gz", ".7z", ".rar", ".tar",
    ".exe", ".dll", ".so", ".pyc", ".pyd", ".mp3", ".mp4", ".avi", ".mkv", ".mov", ".wav", ".pt", ".pth",
    ".onnx", ".bin", ".npy", ".npz", ".h5", ".db", ".sqlite", ".sqlite3", ".docx", ".xlsx", ".pptx", ".woff",
    ".woff2", ".ttf", ".otf", ".class", ".jar", ".iso", ".pkl",
}

_SECRET_ASSIGN = re.compile(
    r"(?i)([A-Za-z0-9_.-]*(?:api[_-]?key|secret|token|passw(?:or)?d|pwd|private[_-]?key|access[_-]?key)[A-Za-z0-9_.-]*)"
    r"(\s*[:=]\s*)(['\"]?)([^\s'\",;]{4,})(['\"]?)")
_SECRET_TOKEN = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b")


def redact_secrets(text: str) -> tuple[str, int]:
    """Mask obvious credentials before text is sent to the LLM. Returns (text, number_of_redactions)."""
    count = 0

    def _assign(m: re.Match) -> str:
        nonlocal count
        count += 1
        return f"{m.group(1)}{m.group(2)}{m.group(3)}[REDACTED]{m.group(5)}"

    def _token(_: re.Match) -> str:
        nonlocal count
        count += 1
        return "[REDACTED]"

    return _SECRET_TOKEN.sub(_token, _SECRET_ASSIGN.sub(_assign, text)), count


def is_link_like(path: str | Path) -> bool:
    """Symlink or NTFS junction. (Not 'any reparse point' - OneDrive placeholders are reparse points too.)"""
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    if isjunction is not None:
        return bool(isjunction(path))
    return os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.abspath(path))


def looks_binary(path: Path) -> bool:
    if path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    try:
        with open(path, "rb") as fh:
            return b"\x00" in fh.read(4096)
    except OSError:
        return True


def norm_extension(ext: str | None) -> str | None:
    return ("." + ext.strip().lstrip(".")).lower() if ext and ext.strip() else None


@dataclass
class WalkBudget:
    max_files: int
    seconds: float
    scanned: int = 0
    hit: str | None = None                       # "file_limit" | "time_limit"
    _deadline: float = field(init=False, default=0.0)

    def __post_init__(self) -> None:
        self._deadline = time.monotonic() + self.seconds

    def exhausted(self) -> bool:
        if self.hit:
            return True
        if self.scanned >= self.max_files:
            self.hit = "file_limit"
        elif time.monotonic() > self._deadline:
            self.hit = "time_limit"
        return self.hit is not None


def walk_files(root: Path, validator: PathValidator, max_depth: int, budget: WalkBudget) -> Iterator[tuple[Path, int]]:
    """Breadth-first, bounded walk. Never follows symlinks/junctions; skips noise dirs, dot-dirs, blocked
    locations and protected file names. Yields (file_path, depth)."""
    queue: deque[tuple[Path, int]] = deque([(root, 0)])
    while queue:
        directory, depth = queue.popleft()
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue                                 # permission denied etc: skip, keep going
        for e in entries:
            if budget.exhausted():
                return
            try:
                is_dir, is_file = e.is_dir(follow_symlinks=False), e.is_file(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if e.name.lower() in NOISE_DIRS or e.name.startswith("."):
                    continue
                full = Path(e.path)
                if depth < max_depth and not is_link_like(full) and not validator.is_blocked(full):
                    queue.append((full, depth + 1))
            elif is_file:
                budget.scanned += 1
                if validator.is_blocked_name(e.name):
                    continue
                yield Path(e.path), depth
