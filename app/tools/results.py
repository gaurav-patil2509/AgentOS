"""Uniform structured result returned by every tool (serialised to JSON for the LLM)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolResult:
    success: bool                       # the operation was carried out without error
    message: str                        # human/LLM readable explanation
    verified: bool = False              # the outcome was independently observed (process/window/data)
    status: str = "ok"                  # machine readable: ok | verified | dispatched_unverified | error code...
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None

    @classmethod
    def ok(cls, message: str, *, verified: bool = True, status: str = "ok", **data: Any) -> "ToolResult":
        return cls(True, message, verified, status, data)

    @classmethod
    def fail(cls, code: str, message: str, **data: Any) -> "ToolResult":
        return cls(False, message, False, code, data, code)

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success, "verified": self.verified, "status": self.status,
            "message": self.message, "error_code": self.error_code, "data": self.data,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), default=str, ensure_ascii=False)
