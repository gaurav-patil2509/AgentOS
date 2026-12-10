"""Five-level permission model. Milestone 2 enables levels 1-3 (level 3 needs approval by default)."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum


class PermissionLevel(IntEnum):
    READ = 1
    APPLICATION_CONTROL = 2
    WRITE = 3
    COMMAND_EXECUTION = 4
    PRIVILEGED = 5


class Decision(str, Enum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


@dataclass(frozen=True)
class PermissionDecision:
    decision: Decision
    level: PermissionLevel
    reason: str

    @property
    def allowed(self) -> bool:
        return self.decision is Decision.ALLOW


_LEVEL_DESCRIPTIONS = {
    PermissionLevel.READ: "List/search/read within allowed directories; inspect applications.",
    PermissionLevel.APPLICATION_CONTROL: "Open applications, folders and files.",
    PermissionLevel.WRITE: "Create/edit/rename/move/copy/delete files (Milestone 2).",
    PermissionLevel.COMMAND_EXECUTION: "Run approved commands (Milestone 4).",
    PermissionLevel.PRIVILEGED: "Administrator operations (never enabled by default).",
}


class PermissionManager:
    """
    enabled_max_level:      hard ceiling of what this build/config may ever do -> above it = DENY.
    auto_approve_max_level: levels <= this run automatically; above it (but enabled) need human approval.
    """

    def __init__(self, enabled_max_level: int = 2, auto_approve_max_level: int = 2) -> None:
        self.enabled_max_level = PermissionLevel(enabled_max_level)
        self.auto_approve_max_level = PermissionLevel(min(auto_approve_max_level, enabled_max_level))

    def evaluate(self, tool_name: str, level: PermissionLevel, force_approval: bool = False) -> PermissionDecision:
        if level > self.enabled_max_level:
            return PermissionDecision(
                Decision.DENY, level,
                f"'{tool_name}' needs permission level {int(level)} ({level.name}) but this installation "
                f"only enables levels up to {int(self.enabled_max_level)}.",
            )
        if level > self.auto_approve_max_level or force_approval:  # force_approval: e.g. delete, always asks
            return PermissionDecision(
                Decision.REQUIRE_APPROVAL, level,
                f"'{tool_name}' (level {int(level)}, {level.name}) requires human approval.",
            )
        return PermissionDecision(Decision.ALLOW, level, "Allowed automatically.")

    def describe(self) -> list[dict]:
        out = []
        for lvl in PermissionLevel:
            if lvl > self.enabled_max_level:
                state = "disabled"
            elif lvl > self.auto_approve_max_level:
                state = "requires_approval"
            else:
                state = "automatic"
            out.append({"level": int(lvl), "name": lvl.name, "state": state, "description": _LEVEL_DESCRIPTIONS[lvl]})
        return out
