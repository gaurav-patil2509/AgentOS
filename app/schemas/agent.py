from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000, description="Natural-language instruction.")
    conversation_id: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$",
        description="Reuse to continue a conversation (context is kept while the server runs). Omit for a new one.")

    model_config = {"json_schema_extra": {"examples": [{"message": "Open VS Code"}]}}


class ActionRecord(BaseModel):
    tool: str
    arguments: dict[str, Any]
    success: bool = Field(description="The operation ran without error.")
    verified: bool = Field(description="The outcome was independently observed (process/window/data).")
    status: str
    message: str
    error_code: str | None = None


class ApprovalCall(BaseModel):
    id: str
    tool: str
    level: str
    arguments: dict[str, Any] = Field(description="Exactly what will run if you approve (long text is shortened).")
    reason: str
    details: str | None = Field(default=None, description="Dry run of what approving will do, e.g. which windows will be closed.")


class ApprovalRequest(BaseModel):
    approval_id: str = Field(description="Send this back in the approve/reject body; it binds your decision to THIS action.")
    task_id: str | None = None
    calls: list[ApprovalCall]


class ApprovalDecision(BaseModel):
    approval_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=500, description="Optional note (shown to the agent on rejection).")


class PendingApprovalInfo(BaseModel):
    task_id: str
    conversation_id: str
    approval: ApprovalRequest


class AgentResponse(BaseModel):
    task_id: str
    conversation_id: str
    status: Literal["completed", "partial", "failed", "awaiting_approval"] = Field(
        description="completed: all actions succeeded and were verified; partial: some failed or are unverified; "
                    "failed: no action succeeded; awaiting_approval: paused until you approve/reject (see `approval`).")
    response: str = Field(description="The agent's natural-language answer.")
    actions: list[ActionRecord] = Field(description="Ground-truth audit of every tool call (independent of the LLM's wording).")
    steps: int
    duration_ms: int
    approval: ApprovalRequest | None = None


class ErrorResponse(BaseModel):
    error: str
    message: str
