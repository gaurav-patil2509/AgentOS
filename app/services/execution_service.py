"""AgentService: owns the compiled graph and runs one task per request."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from app.agent.checkpointer import create_checkpointer
from app.agent.graph import build_graph
from app.config import Settings
from app.errors import AppError
from app.security.permissions import PermissionManager
from app.services.llm_service import build_chat_model, map_llm_error
from app.tools.registry import ToolRegistry

log = logging.getLogger(__name__)


@dataclass
class AgentResult:
    task_id: str
    conversation_id: str
    status: str
    response: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    steps: int = 0
    duration_ms: int = 0
    approval: dict[str, Any] | None = None   # set when status == 'awaiting_approval'


def compute_status(actions: list[dict]) -> str:
    if not actions:
        return "completed"
    ok = [a for a in actions if a["success"]]
    if not ok:
        return "failed"
    if len(ok) < len(actions) or any(not a["verified"] for a in ok):
        return "partial"
    return "completed"


@dataclass
class PendingApproval:
    task_id: str
    conversation_id: str
    approval_id: str
    payload: dict[str, Any]


class AgentService:
    def __init__(self, settings: Settings, registry: ToolRegistry, permissions: PermissionManager,
                 llm_factory: Callable[[Settings], BaseChatModel] = build_chat_model) -> None:
        self.settings, self.registry, self.permissions = settings, registry, permissions
        self._llm_factory = llm_factory
        self._graph = None
        self._checkpointer = create_checkpointer(settings)
        self._pending: dict[str, PendingApproval] = {}   # task_id -> waiting approval (Milestone 7 persists this)

    def _get_graph(self):
        if self._graph is None:  # lazy: the API starts (and /health works) even without LLM config
            llm = self._llm_factory(self.settings)
            self._graph = build_graph(llm, self.registry, self.permissions, self.settings, self._checkpointer)
        return self._graph

    async def run(self, message: str, conversation_id: str | None = None) -> AgentResult:
        conv = conversation_id or uuid.uuid4().hex[:12]
        waiting = next((p for p in self._pending.values() if p.conversation_id == conv), None)
        if waiting:
            raise AppError(409, "approval_pending", f"Conversation '{conv}' is waiting for a decision on task "
                           f"'{waiting.task_id}'. Approve or reject it first (POST /api/tasks/{waiting.task_id}/approve|reject).")
        task_id = uuid.uuid4().hex
        return await self._drive({"messages": [HumanMessage(content=message)], "task_id": task_id}, conv, task_id)

    def pending_approvals(self) -> list[PendingApproval]:
        return list(self._pending.values())

    async def resolve_approval(self, task_id: str, approval_id: str, approved: bool, reason: str | None = None) -> AgentResult:
        pending = self._pending.get(task_id)
        if pending is None:
            raise AppError(404, "no_pending_approval", f"Task '{task_id}' is not waiting for approval.")
        if pending.approval_id != approval_id:
            raise AppError(409, "approval_id_mismatch", "approval_id does not match the pending request; "
                           "re-read it from GET /api/tasks/pending. Approvals are bound to one specific action.")
        del self._pending[task_id]
        try:
            return await self._drive(Command(resume={"approved": approved, "approval_id": approval_id, "reason": reason}),
                                     pending.conversation_id, task_id)
        except Exception:
            self._pending.setdefault(task_id, pending)       # the decision did not get through: keep it pending
            raise

    async def _drive(self, graph_input: Any, conv: str, task_id: str) -> AgentResult:
        graph = self._get_graph()
        config = {"configurable": {"thread_id": conv}, "recursion_limit": 6 * self.settings.agent_max_steps + 10}
        started = time.monotonic()
        try:
            final = await asyncio.wait_for(graph.ainvoke(graph_input, config), timeout=self.settings.agent_timeout_seconds)
        except asyncio.TimeoutError as exc:
            await self._repair_thread(graph, config)
            raise AppError(504, "agent_timeout", f"The task exceeded {self.settings.agent_timeout_seconds:.0f}s.") from exc
        except GraphRecursionError as exc:
            await self._repair_thread(graph, config)
            raise AppError(500, "agent_loop_limit", "The agent exceeded its internal step limit.") from exc
        except AppError:
            raise
        except Exception as exc:
            mapped = map_llm_error(exc)
            if mapped:
                log.warning("LLM error: %s", exc)
                raise mapped from exc
            log.exception("Agent run failed")
            await self._repair_thread(graph, config)
            raise AppError(500, "agent_error", f"Agent failed: {type(exc).__name__}") from exc
        actions = [a for a in final.get("actions", []) if a.get("task_id") == task_id]
        duration = int((time.monotonic() - started) * 1000)
        interrupts = final.get("__interrupt__")
        if interrupts:
            payload = dict(interrupts[0].value)
            self._pending[task_id] = PendingApproval(task_id, conv, payload["approval_id"], payload)
            #summary = "; ".join(f"{c['tool']}({', '.join(f'{k}={v!r}' for k, v in c['arguments'].items())})" for c in payload["calls"])
            summary = "; ".join(f"{c['tool']}({', '.join(f'{k}={v!r}' for k, v in c['arguments'].items())})"
                                + (f" -> {c['details']}" if c.get("details") else "") for c in payload["calls"])
            text = (f"Waiting for your approval before anything is changed: {summary}. "
                    f"Approve with POST /api/tasks/{task_id}/approve or reject with /reject, using approval_id '{payload['approval_id']}'.")
            return AgentResult(task_id, conv, "awaiting_approval", text, actions, final.get("steps", 0), duration, payload)
        return AgentResult(task_id, conv, compute_status(actions), final.get("final_response") or "",
                           actions, final.get("steps", 0), duration)

    @staticmethod
    async def _repair_thread(graph, config) -> None:
        """If a task was interrupted after the LLM asked for tools, close the dangling tool calls so the
        conversation stays valid for the next request on the same thread."""
        try:
            snap = await graph.aget_state(config)
            msgs = snap.values.get("messages", []) if snap else []
            if not msgs or not isinstance(msgs[-1], AIMessage) or not msgs[-1].tool_calls:
                return
            body = json.dumps({"success": False, "verified": False, "status": "cancelled",
                               "message": "Task was interrupted before this tool ran.", "error_code": "cancelled", "data": {}})
            fixes = [ToolMessage(content=body, tool_call_id=c["id"], name=c["name"]) for c in msgs[-1].tool_calls]
            await graph.aupdate_state(config, {"messages": fixes}, as_node="tools")
        except Exception:  # repair is best-effort
            log.warning("Could not repair interrupted thread", exc_info=True)
