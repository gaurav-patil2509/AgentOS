r"""LangGraph StateGraph assembly.

START -> prepare_context -> agent --(tool calls?)--> permission_check --(denied?)--> reject_calls --> agent
                              |                          |   \--(needs approval)--> human_approval --(rejected)--> reject_calls
                              |                          |                              \--(approved)--+
                              |                       (allowed) -----------------------------------> tools -> verify_result --(limit?)--> finalize
                              |                                                                  |                          ^
                              +--(no tool calls)--------------------------------------------> finalize     (else) -> agent  |
finalize -> END
"""
from __future__ import annotations

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from app.agent import routing
from app.agent.nodes import AgentNodes
from app.agent.state import AgentState
from app.config import Settings
from app.security.permissions import PermissionManager
from app.tools.registry import ToolRegistry


def build_graph(llm: BaseChatModel, registry: ToolRegistry, permissions: PermissionManager,
                settings: Settings, checkpointer: BaseCheckpointSaver | None = None):
    n = AgentNodes(llm, registry, permissions, settings)
    g = StateGraph(AgentState)
    g.add_node("prepare_context", n.prepare_context)
    g.add_node("agent", n.agent)
    g.add_node("permission_check", n.permission_check)
    g.add_node("human_approval", n.human_approval)
    g.add_node("reject_calls", n.reject_calls)
    g.add_node("tools", ToolNode(registry.tools, handle_tool_errors=True))
    g.add_node("verify_result", n.verify_result)
    g.add_node("finalize", n.finalize)

    g.add_edge(START, "prepare_context")
    g.add_edge("prepare_context", "agent")
    g.add_conditional_edges("agent", routing.route_after_agent, ["permission_check", "finalize"])
    g.add_conditional_edges("permission_check", routing.route_after_permission, ["reject_calls", "human_approval", "tools"])
    g.add_conditional_edges("human_approval", routing.route_after_approval, ["reject_calls", "tools"])
    g.add_edge("reject_calls", "agent")
    g.add_edge("tools", "verify_result")
    g.add_conditional_edges("verify_result", routing.route_after_verify, ["agent", "finalize"])
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)
