"""Write tools (permission level 3, human approval required). Every operation is verified by re-reading the disk.

Rules enforced here: nothing is ever silently overwritten (except write_file on an existing file, which is the
point of that tool), no executable/script types are created, .git is untouchable, approved roots are protected,
symlinks/junctions are never followed, and protected file names (.env, keys...) are never copied."""
from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from pathlib import Path

from app.security.path_validator import WRITE_BLOCKED_EXTENSIONS, PathValidationError, _is_within
from app.tools.context import ToolContext
from app.tools.files.fsutil import is_link_like
from app.tools.results import ToolResult


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _too_big(ctx: ToolContext, content: str) -> ToolResult | None:
    size = len(content.encode("utf-8"))
    if size > ctx.settings.fs_max_write_bytes:
        return ToolResult.fail("content_too_large", f"Content is {size:,} bytes; the limit is {ctx.settings.fs_max_write_bytes:,}.")
    return None


def _os_fail(exc: OSError, p: Path) -> ToolResult:
    if isinstance(exc, PermissionError):
        return ToolResult.fail("permission_error", f"Windows denied the operation on '{p}' (read-only, in use, or no rights).", path=str(p))
    return ToolResult.fail("os_error", f"{type(exc).__name__}: {exc}", path=str(p))


# ------------------------------------------------------------------------------------------ create
def create_directory(ctx: ToolContext, path: str) -> ToolResult:
    try:
        p = ctx.validator.validate_write_target(path, require_parent=False)
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    try:
        p.mkdir(parents=True)
    except OSError as exc:
        return _os_fail(exc, p)
    if p.is_dir():
        return ToolResult.ok(f"Created folder '{p}'.", status="verified", path=str(p), verification_method="stat")
    return ToolResult(True, f"mkdir returned but '{p}' was not found afterwards.", False, "dispatched_unverified", {"path": str(p)})


def create_file(ctx: ToolContext, path: str, content: str = "") -> ToolResult:
    if (big := _too_big(ctx, content)) is not None:
        return big
    try:
        p = ctx.validator.validate_write_target(path)
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    data = content.encode("utf-8")
    try:
        with open(p, "xb") as fh:                      # 'x' = fail if it appeared since validation (race-safe)
            fh.write(data)
    except FileExistsError:
        return ToolResult.fail("already_exists", f"Already exists: {p}.", path=str(p))
    except OSError as exc:
        return _os_fail(exc, p)
    if p.is_file() and _sha256(p) == hashlib.sha256(data).hexdigest():
        return ToolResult.ok(f"Created '{p.name}' ({len(data):,} bytes); content read back and matched.",
                             status="verified", path=str(p), size_bytes=len(data), verification_method="sha256")
    return ToolResult(False, f"'{p}' was written but its content did not match what was requested.", False, "verification_failed", {"path": str(p)})


# ------------------------------------------------------------------------------------------ write
def write_file(ctx: ToolContext, path: str, content: str, mode: str = "overwrite") -> ToolResult:
    if mode not in ("overwrite", "append"):
        return ToolResult.fail("invalid_mode", "mode must be 'overwrite' or 'append'.")
    if (big := _too_big(ctx, content)) is not None:
        return big
    try:
        p = ctx.validator.validate_modifiable(path, kind="file")
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    if p.suffix.lower() in WRITE_BLOCKED_EXTENSIONS:
        return ToolResult.fail("executable_blocked", f"Editing '{p.suffix}' files is blocked.", path=str(p))
    data = content.encode("utf-8")
    before = p.stat().st_size
    try:
        if mode == "append":
            with open(p, "ab") as fh:
                fh.write(data)
            ok = p.stat().st_size == before + len(data)
        else:                                           # atomic: write temp file next to target, then replace
            tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, p)
            finally:
                tmp.unlink(missing_ok=True)
            ok = _sha256(p) == hashlib.sha256(data).hexdigest()
    except OSError as exc:
        return _os_fail(exc, p)
    if ok:
        return ToolResult.ok(f"{'Appended to' if mode == 'append' else 'Overwrote'} '{p.name}' ({len(data):,} bytes written); verified on disk.",
                             status="verified", path=str(p), mode=mode, previous_size_bytes=before,
                             new_size_bytes=p.stat().st_size, verification_method="sha256" if mode == "overwrite" else "size")
    return ToolResult(False, f"'{p.name}' was modified but verification failed.", False, "verification_failed", {"path": str(p)})


# ------------------------------------------------------------------------------------------ rename / move
def rename_file(ctx: ToolContext, path: str, new_name: str) -> ToolResult:
    name = (new_name or "").strip()
    if not name or name in (".", "..") or any(c in name for c in '\\/:*?"<>|') or name.endswith((" ", ".")):
        return ToolResult.fail("invalid_name", "new_name must be a plain file/folder name (no path separators or special characters).")
    try:
        src = ctx.validator.validate_modifiable(path)
        target = src.with_name(name)
        if os.path.normcase(str(target)) == os.path.normcase(str(src)):
            if target.name == src.name:
                return ToolResult.fail("unchanged", "The new name is the same as the current name.", path=str(src))
            dst = ctx.validator.validate_write_target(str(target), must_not_exist=False)   # case-only rename
        else:
            dst = ctx.validator.validate_write_target(str(target))
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    try:
        os.rename(src, dst)
    except OSError as exc:
        return _os_fail(exc, src)
    if dst.exists() and dst.name == name and (os.path.normcase(str(src)) == os.path.normcase(str(dst)) or not src.exists()):
        return ToolResult.ok(f"Renamed '{src.name}' to '{dst.name}'.", status="verified", old_path=str(src), path=str(dst), verification_method="stat")
    return ToolResult(False, "Rename was requested but the result could not be confirmed.", False, "verification_failed", {"path": str(dst)})


def move_file(ctx: ToolContext, source: str, destination: str) -> ToolResult:
    try:
        src = ctx.validator.validate_modifiable(source)
        dst = ctx.validator.validate_write_target(destination)
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=source)
    if src.is_dir() and _is_within(dst, src):
        return ToolResult.fail("invalid_destination", "A folder cannot be moved into itself.", path=str(src))
    size = src.stat().st_size if src.is_file() else None
    try:
        shutil.move(str(src), str(dst))
    except OSError as exc:
        return _os_fail(exc, src)
    if dst.exists() and not src.exists() and (size is None or dst.stat().st_size == size):
        return ToolResult.ok(f"Moved '{src.name}' to '{dst}'.", status="verified", old_path=str(src), path=str(dst), verification_method="stat")
    return ToolResult(False, "Move was requested but the result could not be confirmed.", False, "verification_failed", {"path": str(dst)})


# ------------------------------------------------------------------------------------------ copy
def _plan_dir_copy(ctx: ToolContext, src: Path) -> tuple[list[Path], list[Path], int, int] | ToolResult:
    """(dirs, files, total_bytes, skipped) relative to src, or a failure if limits are exceeded."""
    s = ctx.settings
    dirs: list[Path] = []
    files: list[Path] = []
    total = skipped = 0
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        keep = []
        for d in dirnames:
            full = Path(dirpath) / d
            if d.lower() == ".git" or is_link_like(full) or ctx.validator.is_blocked(full):
                skipped += 1
            else:
                keep.append(d)
        dirnames[:] = keep
        rel = Path(dirpath).relative_to(src)
        dirs.append(rel)
        for f in filenames:
            fp = Path(dirpath) / f
            if ctx.validator.is_blocked_name(f) or is_link_like(fp):
                skipped += 1
                continue
            try:
                total += fp.stat().st_size
            except OSError:
                skipped += 1
                continue
            files.append(rel / f)
            if len(files) > s.fs_max_copy_files or total > s.fs_max_copy_bytes:
                return ToolResult.fail("copy_too_large", f"Folder exceeds the copy limits ({s.fs_max_copy_files} files / "
                                       f"{s.fs_max_copy_bytes:,} bytes).", path=str(src))
    return dirs, files, total, skipped


def copy_file(ctx: ToolContext, source: str, destination: str) -> ToolResult:
    try:
        src = ctx.validator.validate(source, kind="any")
        dst = ctx.validator.validate_write_target(destination)
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=source)
    if src.is_dir() and _is_within(dst, src):
        return ToolResult.fail("invalid_destination", "A folder cannot be copied into itself.", path=str(src))
    try:
        if src.is_file():
            shutil.copy2(src, dst)
            if dst.is_file() and _sha256(src) == _sha256(dst):
                return ToolResult.ok(f"Copied '{src.name}' to '{dst}'; checksums match.", status="verified",
                                     source=str(src), path=str(dst), verification_method="sha256")
            return ToolResult(False, "Copy finished but checksums differ.", False, "verification_failed", {"path": str(dst)})
        plan = _plan_dir_copy(ctx, src)
        if isinstance(plan, ToolResult):
            return plan
        dirs, files, total, skipped = plan
        for d in dirs:
            (dst / d).mkdir(parents=True, exist_ok=True)
        for f in files:
            shutil.copy2(src / f, dst / f)
    except OSError as exc:
        return _os_fail(exc, src)
    copied = sum(1 for f in files if (dst / f).is_file())
    if copied == len(files):
        return ToolResult.ok(f"Copied folder '{src.name}' to '{dst}' ({copied} files, {total:,} bytes"
                             + (f"; {skipped} protected/linked/.git items skipped)" if skipped else ")"),
                             status="verified", source=str(src), path=str(dst), files_copied=copied,
                             items_skipped=skipped, verification_method="file_count")
    return ToolResult(False, f"Only {copied} of {len(files)} files were found in the copy.", False, "verification_failed", {"path": str(dst)})


# ------------------------------------------------------------------------------------------ delete
def delete_file(ctx: ToolContext, path: str, recursive: bool = False) -> ToolResult:
    """Moves to the Recycle Bin (recoverable). Always requires explicit human approval (force_approval)."""
    try:
        from send2trash import send2trash
    except ImportError:
        return ToolResult.fail("recycle_bin_unavailable", "send2trash is not installed, so a recoverable delete is impossible. "
                               "Run: pip install send2trash")
    try:
        p = ctx.validator.validate_modifiable(path)
    except PathValidationError as e:
        return ToolResult.fail(e.code, e.message, path=path)
    if p.is_dir() and any(p.iterdir()) and not recursive:
        return ToolResult.fail("directory_not_empty", f"'{p.name}' is not empty. Set recursive=true to delete it with its contents.", path=str(p))
    try:
        send2trash(str(p))
    except OSError as exc:
        return _os_fail(exc, p)
    if not p.exists():
        return ToolResult.ok(f"Moved '{p.name}' to the Recycle Bin.", status="verified", path=str(p), recoverable=True, verification_method="stat")
    return ToolResult(False, f"'{p.name}' still exists after the delete request.", False, "verification_failed", {"path": str(p)})
