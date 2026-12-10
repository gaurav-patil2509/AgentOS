"""Read-only filesystem tools (permission level 1): list, search, read, metadata, project tree."""
from __future__ import annotations

import fnmatch
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from app.security.path_validator import PathValidationError
from app.tools.context import ToolContext
from app.tools.files.fsutil import (WalkBudget, is_link_like, looks_binary, norm_extension, redact_secrets,
                                    walk_files)
from app.tools.folders.folders import NOISE_DIRS, resolve_folder
from app.tools.results import ToolResult

MAX_REGEX_LENGTH = 200
MAX_LINE_CHARS = 2000
MAX_COLLECTED_MATCHES = 1000
KEY_FILES = ("README.md", "README.txt", "requirements.txt", "pyproject.toml", "setup.py", "package.json",
             "main.py", "app.py", "manage.py", "Dockerfile", "pytest.ini", "Makefile")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def _dir_or_error(ctx: ToolContext, target: str) -> tuple[Path | None, ToolResult | None]:
    r = resolve_folder(ctx, target)
    if r.path is None:
        return None, ToolResult.fail(r.code, r.message, target=target, candidates=r.candidates)
    return r.path, None


# ------------------------------------------------------------------------------------------ list_directory
def list_directory(ctx: ToolContext, path: str, limit: int = 50, offset: int = 0) -> ToolResult:
    d, err = _dir_or_error(ctx, path)
    if err:
        return err
    s = ctx.settings
    limit, offset = max(1, min(limit, s.fs_max_list_entries)), max(0, offset)
    rows, hidden = [], 0
    try:
        with os.scandir(d) as it:
            for e in it:
                if ctx.validator.is_blocked_name(e.name):
                    hidden += 1
                    continue
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                rows.append((not is_dir, e.name.lower(), e.name, is_dir, st))
    except PermissionError:
        return ToolResult.fail("permission_error", f"Windows denied access to '{d}'.", path=str(d))
    except OSError as exc:
        return ToolResult.fail("os_error", f"Could not list '{d}': {exc}", path=str(d))
    rows.sort(key=lambda r: (r[0], r[1]))                       # folders first, then A-Z
    page = rows[offset: offset + limit]
    entries = [{"name": n, "type": "dir" if isdir else "file", "size_bytes": None if isdir else st.st_size,
                "modified": _iso(st.st_mtime)} for _, _, n, isdir, st in page]
    more = offset + limit < len(rows)
    return ToolResult.ok(f"'{d}' has {len(rows)} visible entries; returning {len(entries)} from offset {offset}.",
                         path=str(d), total=len(rows), offset=offset, returned=len(entries), has_more=more,
                         next_offset=offset + limit if more else None, protected_entries_hidden=hidden,
                         entries=entries)


# ------------------------------------------------------------------------------------------ search_files
def search_files(ctx: ToolContext, root: str, name: str | None = None, extension: str | None = None,
                 limit: int = 50, offset: int = 0, max_depth: int = 8) -> ToolResult:
    base, err = _dir_or_error(ctx, root)
    if err:
        return err
    ext = norm_extension(extension)
    if not name and not ext:
        return ToolResult.fail("missing_criteria", "Give a file name pattern and/or an extension to search for.")
    s = ctx.settings
    limit, offset = max(1, min(limit, s.fs_max_search_results)), max(0, offset)
    needle = (name or "").lower()
    use_glob = any(c in needle for c in "*?[")
    budget = WalkBudget(s.fs_max_scan_files, s.fs_search_time_budget_seconds)
    found: list[tuple[str, int]] = []
    for fp, _depth in walk_files(base, ctx.validator, max(0, min(max_depth, 12)), budget):
        fname = fp.name.lower()
        if ext and fp.suffix.lower() != ext:
            continue
        if needle and not (fnmatch.fnmatch(fname, needle) if use_glob else needle in fname):
            continue
        try:
            size = fp.stat().st_size
        except OSError:
            continue
        found.append((str(fp.relative_to(base)), size))
        if len(found) >= MAX_COLLECTED_MATCHES:
            break
    page = found[offset: offset + limit]
    capped = len(found) >= MAX_COLLECTED_MATCHES
    more = offset + limit < len(found)
    return ToolResult.ok(
        f"Found {len(found)}{'+' if capped else ''} matching file(s) under '{base}'; returning {len(page)}.",
        root=str(base), total_matches=len(found), offset=offset, has_more=more,
        next_offset=offset + limit if more else None, files_scanned=budget.scanned,
        search_incomplete=bool(budget.hit) or capped, stopped_because=budget.hit or ("match_cap" if capped else None),
        files=[{"path": p, "size_bytes": sz} for p, sz in page])


# ------------------------------------------------------------------------------------------ search_file_content
def search_file_content(ctx: ToolContext, root: str, query: str, extension: str | None = None, regex: bool = False,
                        case_sensitive: bool = False, limit: int = 30, max_depth: int = 8) -> ToolResult:
    base, err = _dir_or_error(ctx, root)
    if err:
        return err
    if not query or not query.strip():
        return ToolResult.fail("missing_criteria", "The search text is empty.")
    if regex and len(query) > MAX_REGEX_LENGTH:
        return ToolResult.fail("invalid_regex", f"Regex is too long (max {MAX_REGEX_LENGTH} characters).")
    try:
        pattern = re.compile(query if regex else re.escape(query), 0 if case_sensitive else re.IGNORECASE)
    except re.error as exc:
        return ToolResult.fail("invalid_regex", f"Invalid regular expression: {exc}")
    s = ctx.settings
    limit = max(1, min(limit, s.fs_max_search_results))
    ext = norm_extension(extension)
    budget = WalkBudget(s.fs_max_scan_files, s.fs_search_time_budget_seconds)
    matches: list[dict] = []
    files_read = skipped_large = skipped_binary = redactions = 0
    truncated = False
    for fp, _depth in walk_files(base, ctx.validator, max(0, min(max_depth, 12)), budget):
        if ext and fp.suffix.lower() != ext:
            continue
        try:
            if fp.stat().st_size > s.fs_max_content_file_bytes:
                skipped_large += 1
                continue
        except OSError:
            continue
        if looks_binary(fp):
            skipped_binary += 1
            continue
        files_read += 1
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                for n, line in enumerate(fh, start=1):
                    line = line.rstrip("\r\n")[:MAX_LINE_CHARS]
                    if pattern.search(line):
                        text, k = redact_secrets(line.strip()[:200])
                        redactions += k
                        matches.append({"file": str(fp.relative_to(base)), "line": n, "text": text})
                        if len(matches) >= limit:
                            truncated = True
                            break
        except OSError:
            continue
        if truncated:
            break
    return ToolResult.ok(
        f"{len(matches)} match(es) for '{query}' in {files_read} text file(s) under '{base}'"
        + ("; more may exist (limit reached)." if truncated else "."),
        root=str(base), matches=matches, files_searched=files_read, skipped_large_files=skipped_large,
        skipped_binary_files=skipped_binary, truncated=truncated, search_incomplete=bool(budget.hit) or truncated,
        stopped_because=budget.hit or ("limit" if truncated else None), secrets_redacted=redactions)


# ------------------------------------------------------------------------------------------ read_file
def read_file(ctx: ToolContext, path: str, start_line: int = 1, max_lines: int = 200) -> ToolResult:
    try:
        p = ctx.validator.validate(path, kind="file")
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    s = ctx.settings
    try:
        size = p.stat().st_size
    except OSError as exc:
        return ToolResult.fail("os_error", f"Cannot stat file: {exc}", path=str(p))
    if size > s.fs_max_readable_file_bytes:
        return ToolResult.fail("file_too_large", f"'{p.name}' is {size:,} bytes; the read limit is "
                               f"{s.fs_max_readable_file_bytes:,}. Use search_file_content to find the part you need.", path=str(p))
    if looks_binary(p):
        return ToolResult.fail("binary_file", f"'{p.name}' looks like a binary file; it cannot be read as text.", path=str(p))
    start, max_lines = max(1, start_line), max(1, min(max_lines, s.fs_max_read_lines))
    lines: list[str] = []
    used, more, byte_capped, last_n = 0, False, False, start - 1
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            for n, raw in enumerate(fh, start=1):
                if n < start:
                    continue
                text = raw.rstrip("\r\n")[:MAX_LINE_CHARS]
                if len(lines) >= max_lines:
                    more = True
                    break
                cost = len(text.encode("utf-8", "replace")) + 1
                if used + cost > s.fs_max_read_bytes:
                    more, byte_capped = True, True
                    break
                lines.append(text)
                used += cost
                last_n = n
    except PermissionError:
        return ToolResult.fail("permission_error", f"Windows denied access to '{p.name}'.", path=str(p))
    except OSError as exc:
        return ToolResult.fail("os_error", f"Could not read '{p.name}': {exc}", path=str(p))
    if not lines and start > 1:
        return ToolResult.fail("beyond_end", f"'{p.name}' has fewer than {start} lines.", path=str(p))
    body, redactions = redact_secrets("\n".join(f"{start + i:>5}| {t}" for i, t in enumerate(lines)))
    return ToolResult.ok(
        f"Read lines {start}-{last_n} of '{p.name}' ({size:,} bytes)" + ("; more remains." if more else "; end of file reached."),
        path=str(p), start_line=start, end_line=last_n, has_more=more, next_start_line=last_n + 1 if more else None,
        truncated_by_size=byte_capped, secrets_redacted=redactions, content=body)


# ------------------------------------------------------------------------------------------ get_file_metadata
def get_file_metadata(ctx: ToolContext, path: str) -> ToolResult:
    try:
        p = ctx.validator.validate(path, kind="any")
        st = p.stat()
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    except OSError as exc:
        return ToolResult.fail("os_error", f"Cannot read metadata: {exc}", path=path)
    is_dir = p.is_dir()
    data = {"path": str(p), "name": p.name, "type": "dir" if is_dir else "file", "size_bytes": None if is_dir else st.st_size,
            "extension": p.suffix.lower() or None, "created": _iso(st.st_ctime), "modified": _iso(st.st_mtime),
            "read_only": not os.access(p, os.W_OK)}
    if not is_dir:
        data["looks_binary"] = looks_binary(p)
    return ToolResult.ok(f"Metadata for '{p.name}'.", **data)


# ------------------------------------------------------------------------------------------ project_tree
def project_tree(ctx: ToolContext, root: str, max_depth: int = 3, max_entries: int = 150) -> ToolResult:
    base, err = _dir_or_error(ctx, root)
    if err:
        return err
    max_depth, max_entries = max(1, min(max_depth, 6)), max(10, min(max_entries, 400))
    lines: list[str] = []
    ext_count: Counter[str] = Counter()
    truncated = False

    def visit(directory: Path, depth: int) -> None:
        nonlocal truncated
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError:
            return
        for e in entries:
            if len(lines) >= max_entries:
                truncated = True
                return
            name = e.name
            try:
                is_dir = e.is_dir(follow_symlinks=False)
                is_file = e.is_file(follow_symlinks=False)
            except OSError:
                continue
            indent = "  " * depth
            if is_dir:
                if name.lower() in NOISE_DIRS or name.startswith(".") or is_link_like(e.path) or ctx.validator.is_blocked(Path(e.path)):
                    continue
                lines.append(f"{indent}{name}/")
                if depth + 1 < max_depth:
                    visit(Path(e.path), depth + 1)
            elif is_file and not ctx.validator.is_blocked_name(name):
                lines.append(f"{indent}{name}")
                ext_count[Path(name).suffix.lower() or "(none)"] += 1

    visit(base, 0)
    key_files = [k for k in KEY_FILES if (base / k).is_file()]
    return ToolResult.ok(f"Tree of '{base}' (depth {max_depth}, {len(lines)} entries{', truncated' if truncated else ''}).",
                         root=str(base), tree="\n".join(lines), key_files_at_root=key_files,
                         file_types=dict(ext_count.most_common(10)), truncated=truncated)
