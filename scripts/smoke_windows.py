"""Exercise the REAL Windows tools directly (no LLM, no API). Use this first on your PC.

  python scripts/smoke_windows.py status
  python scripts/smoke_windows.py apps [query]
  python scripts/smoke_windows.py app "Notepad"
  python scripts/smoke_windows.py folder downloads
  python scripts/smoke_windows.py vscode VisionOccupancy
  python scripts/smoke_windows.py file "C:/Users/you/Documents/notes.txt"
  python scripts/smoke_windows.py files VisionOccupancy py
  
Milestone 3 (real window control):
  python scripts/smoke_windows.py windows [filter]     # list open windows
  python scripts/smoke_windows.py appstatus "Chrome"   # installed? running?
  python scripts/smoke_windows.py focus "Notepad"      # bring to front, verified
  python scripts/smoke_windows.py close "Notepad"      # shows what it would close, asks y/N, then closes politely
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.main import build_container  # noqa: E402
from app.tools.files import files as F  # noqa: E402
from app.tools.folders import folders as D  # noqa: E402
from app.tools.applications.launcher import launch_application  # noqa: E402
from app.tools.system import system_info as S  # noqa: E402
from app.tools.applications import window_control as WC  # noqa: E402


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    s = get_settings()
    c = build_container(s)
    ctx, cmd, rest = c.ctx, argv[0], argv[1:]
    if cmd == "status":
        res = S.get_system_info(ctx)
        res.data["approved_directories"] = [str(p) for p in ctx.validator.allowed_roots]
        res.data["projects"] = S.list_configured_projects(ctx).data["projects"]
    elif cmd == "apps":
        res = S.list_installed_applications(ctx, rest[0] if rest else None, 500)
    elif cmd == "app":
        res = launch_application(ctx.apps, rest[0], s.launch_verify_timeout_seconds)
    elif cmd == "folder":
        res = D.open_folder_in_explorer(ctx, rest[0])
    elif cmd == "vscode":
        res = D.open_folder_in_vscode(ctx, rest[0])
    elif cmd == "file":
        res = F.open_file(ctx, rest[0])
    elif cmd == "files":
        res = F.list_project_files(ctx, rest[0], rest[1] if len(rest) > 1 else None)
    elif cmd == "windows":
        res = WC.list_windows(ctx, rest[0] if rest else None, 100)
    elif cmd == "appstatus":
        res = WC.application_status(ctx, rest[0])
    elif cmd == "focus":
        res = WC.focus_window(ctx, rest[0])
    elif cmd == "close":
        print(WC.preview_close(ctx, rest[0], None, "--all" in rest))
        if input("Close these windows? [y/N] ").strip().lower() != "y":
            print("Aborted - nothing was closed.")
            return 0
        res = WC.close_application(ctx, rest[0], None, "--all" in rest)
    else:
        print(__doc__)
        return 2
    print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
    return 0 if res.success and (res.verified or cmd in ("apps", "status", "files", "windows", "appstatus")) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
