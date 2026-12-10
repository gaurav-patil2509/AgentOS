"""Conditional-edge functions."""
from __future__ import annotations

from langchain_core.messages import AIMessage

from app.agent.state import AgentState


def route_after_agent(state: AgentState) -> str:
    last = state["messages"][-1]
    return "permission_check" if isinstance(last, AIMessage) and last.tool_calls else "finalize"


def route_after_permission(state: AgentState) -> str:
    if state.get("denials"):
        return "reject_calls"
    return "human_approval" if state.get("pending_approval") else "tools"


def route_after_approval(state: AgentState) -> str:
    return "reject_calls" if state.get("denials") else "tools"


def route_after_verify(state: AgentState) -> str:
    return "finalize" if state.get("stop_reason") else "agent"
