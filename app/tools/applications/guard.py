"""What the agent must NEVER close: Windows itself, and the program (or terminal/editor) that is running the agent."""
from __future__ import annotations

import os

import psutil

# Windows core components. Closing/killing these can log the user out or crash the session.
PROTECTED_PROCESSES = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
    "svchost.exe", "dwm.exe", "fontdrvhost.exe", "sihost.exe", "ctfmon.exe", "msmpeng.exe", "securityhealthservice.exe",
    "securityhealthsystray.exe", "lockapp.exe", "logonui.exe", "userinit.exe",
}
# When walking up the parent chain we stop here: explorer.exe often (indirectly) started the terminal, but that
# must not make every File Explorer window "protected".
_CHAIN_STOP = {"explorer.exe", "services.exe", "svchost.exe", "winlogon.exe", "userinit.exe", "wininit.exe"}


def protected_pids() -> set[int]:
    """This server's PID plus its parents (uvicorn reloader, shell, Windows Terminal / VS Code that hosts it)."""
    pids = {os.getpid()}
    try:
        for parent in psutil.Process().parents():
            if parent.name().lower() in _CHAIN_STOP:
                break
            pids.add(parent.pid)
    except psutil.Error:
        pass
    return pids


def why_protected(pid: int, process_name: str, own: set[int] | None = None) -> str | None:
    """Reason this window may not be closed by the agent, or None if it may."""
    if pid in (own if own is not None else protected_pids()):
        return ("it belongs to the program that is running this agent (or the terminal/editor that started it); "
                "closing it would stop the agent")
    if process_name.lower() in PROTECTED_PROCESSES:
        return "it is a core Windows component"
    return None