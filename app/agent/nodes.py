"""Graph nodes. Each node is a small, single-purpose function over AgentState."""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, trim_messages
from langgraph.types import interrupt

from app.agent.prompts import build_system_prompt
from app.agent.state import AgentState
from app.config import Settings
from app.security.permissions import Decision, PermissionLevel, PermissionManager
from app.tools.registry import ToolRegistry

log = logging.getLogger(__name__)


def _content_text(msg: AIMessage) -> str:
    if isinstance(msg.content, str):
        return msg.content.strip()
    return " ".join(b.get("text", "") for b in msg.content if isinstance(b, dict)).strip()


def _preview_args(args: dict[str, Any]) -> dict[str, Any]:
    """Arguments shown to the human for approval: long text is shortened, nothing is hidden otherwise."""
    out: dict[str, Any] = {}
    for k, v in args.items():
        out[k] = v[:300] + f"... [{len(v)} characters in total]" if isinstance(v, str) and len(v) > 300 else v
    return out


class AgentNodes:
    def __init__(self, llm: BaseChatModel, registry: ToolRegistry, permissions: PermissionManager, settings: Settings):
        self.llm_with_tools = llm.bind_tools(registry.tools)
        self.registry = registry
        self.permissions = permissions
        self.settings = settings

    # 1. Context preparation: reset per-task counters. History itself is restored by the checkpointer.
    def prepare_context(self, state: AgentState) -> dict[str, Any]:
        return {"steps": 0, "denials": [], "pending_approval": None, "final_response": None, "stop_reason": None}

    # 2. Understand + plan + select tools: the LLM decides (no keyword routing anywhere).
    async def agent(self, state: AgentState) -> dict[str, Any]:
        history = trim_messages(
            state["messages"], strategy="last", token_counter=len,
            max_tokens=self.settings.history_max_messages, start_on="human", include_system=False,
        ) or state["messages"]
        prompt = [SystemMessage(content=build_system_prompt(list(self.settings.project_directories)))] + list(history)
        response = await self.llm_with_tools.ainvoke(prompt)
        return {"messages": [response]}

    # 3. Permission validation of every requested tool call BEFORE anything executes.
    #    DENY -> whole batch refused.  REQUIRE_APPROVAL -> routed to the human_approval node.
    def permission_check(self, state: AgentState) -> dict[str, Any]:
        last: AIMessage = state["messages"][-1]
        write_calls = [c for c in last.tool_calls
                       if (sp := self.registry.specs.get(c["name"])) is not None and sp.level >= PermissionLevel.WRITE]
        denials: list[dict[str, Any]] = []
        needs_approval: list[dict[str, Any]] = []
        for call in last.tool_calls:
            spec = self.registry.specs.get(call["name"])
            if spec is None:
                denials.append({"id": call["id"], "tool": call["name"], "decision": "deny",
                                "reason": f"Unknown tool '{call['name']}'."})
                continue
            if len(write_calls) > 1 and spec.level >= PermissionLevel.WRITE:
                # parallel tool calls run concurrently: dependent writes (mkdir then create_file) would race.
                denials.append({"id": call["id"], "tool": spec.name, "decision": "deny",
                                "reason": "Only one write operation may be requested per step. Issue write "
                                          "operations one at a time and wait for each result."})
                continue
            verdict = self.permissions.evaluate(spec.name, spec.level, spec.force_approval)
            if verdict.decision is Decision.DENY:
                denials.append({"id": call["id"], "tool": spec.name, "decision": "deny", "reason": verdict.reason})
            elif verdict.decision is Decision.REQUIRE_APPROVAL:
                needs_approval.append({"id": call["id"], "tool": spec.name, "level": spec.level.name,
                                       "arguments": _preview_args(call["args"]), "reason": verdict.reason,
                                       "details": self.registry.preview(spec.name, call["args"])})
        pending = None
        if needs_approval and not denials:
            pending = {"approval_id": uuid.uuid4().hex[:12], "task_id": state.get("task_id"), "calls": needs_approval}
        return {"denials": denials, "pending_approval": pending}

    # 3a. Human-in-the-loop. interrupt() pauses the graph and persists state in the checkpointer; the API returns
    #     "awaiting_approval". Command(resume=...) re-enters this node and interrupt() returns the human's decision.
    #     Approval covers exactly this batch (identified by approval_id) - never later actions.
    def human_approval(self, state: AgentState) -> dict[str, Any]:
        pending = state["pending_approval"]
        decision = interrupt({"type": "approval_request", **pending})
        if (isinstance(decision, dict) and decision.get("approved") is True
                and decision.get("approval_id") == pending["approval_id"]):
            return {"pending_approval": None}
        why = decision.get("reason") if isinstance(decision, dict) else None
        return {"pending_approval": None,
                "denials": [{"id": c["id"], "tool": c["tool"], "decision": "rejected",
                             "reason": f"The user REJECTED '{c['tool']}'." + (f" Reason: {why}" if why else "")}
                            for c in pending["calls"]]}

    # 3b. If anything was denied/rejected, nothing in the batch runs; every call gets a ToolMessage (valid history).
    def reject_calls(self, state: AgentState) -> dict[str, Any]:
        last: AIMessage = state["messages"][-1]
        denied = {d["id"]: d for d in state["denials"]}
        messages, actions = [], []
        for call in last.tool_calls:
            d = denied.get(call["id"])
            if d:
                status = "rejected_by_user" if d["decision"] == "rejected" else "permission_denied"
                body = {"success": False, "verified": False, "status": status,
                        "message": d["reason"] + " Do not retry this action unless the user asks again.",
                        "error_code": status, "data": {}}
            else:
                body = {"success": False, "verified": False, "status": "skipped",
                        "message": "Not executed because another tool call in the same step was denied. "
                                   "Re-issue it separately if still needed.", "error_code": "skipped", "data": {}}
            messages.append(ToolMessage(content=json.dumps(body), tool_call_id=call["id"], name=call["name"]))
            actions.append(self._action(state, call, body))
        return {"messages": messages, "actions": actions, "denials": [], "steps": state.get("steps", 0) + 1}

    # 4. Tool execution is LangGraph's prebuilt ToolNode (wired in graph.py).

    # 5. Result verification: record outcomes, flag unverified results, enforce the step budget.
    def verify_result(self, state: AgentState) -> dict[str, Any]:
        msgs = state["messages"]
        idx = max(i for i, m in enumerate(msgs) if isinstance(m, AIMessage))
        ai: AIMessage = msgs[idx]
        calls = {c["id"]: c for c in ai.tool_calls}
        actions, unverified = [], []
        for m in msgs[idx + 1:]:
            if not isinstance(m, ToolMessage):
                continue
            try:
                body = json.loads(m.content if isinstance(m.content, str) else str(m.content))
            except json.JSONDecodeError:
                body = {"success": False, "verified": False, "status": "unparseable", "message": str(m.content)}
            actions.append(self._action(state, calls.get(m.tool_call_id, {"name": m.name, "args": {}}), body))
            if body.get("success") and not body.get("verified"):
                unverified.append(m.name)
        steps = state.get("steps", 0) + 1
        update: dict[str, Any] = {"actions": actions, "steps": steps}
        new_msgs: list = []
        if unverified:
            new_msgs.append(HumanMessage(content=(
                f"[verification-note] Result of {', '.join(unverified)} could not be verified. "
                "Do not claim it succeeded; tell the user it was requested but not confirmed.")))
        if steps >= self.settings.agent_max_steps:
            update["stop_reason"] = "step_limit"
        if new_msgs:
            update["messages"] = new_msgs
        return update

    # 6. Final response.
    def finalize(self, state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        if state.get("stop_reason") == "step_limit":
            text = (f"I stopped after {self.settings.agent_max_steps} tool steps without finishing. "
                    "Here is what happened so far: " + "; ".join(
                        f"{a['tool']}: {a['status']}" for a in state.get("actions", []) if a.get("task_id") == state.get("task_id")))
            return {"messages": [AIMessage(content=text)], "final_response": text}
        text = _content_text(last) if isinstance(last, AIMessage) else ""
        if not text:
            text = "I could not produce a valid action or answer for that request. Please rephrase it."
            return {"messages": [AIMessage(content=text)], "final_response": text}
        return {"final_response": text}

    @staticmethod
    def _action(state: AgentState, call: dict, body: dict) -> dict[str, Any]:
        return {"task_id": state.get("task_id"), "tool": call.get("name"), "arguments": call.get("args", {}),
                "success": bool(body.get("success")), "verified": bool(body.get("verified")),
                "status": body.get("status", ""), "message": body.get("message", ""),
                "error_code": body.get("error_code")}
