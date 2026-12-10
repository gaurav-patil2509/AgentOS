"""Graph state. `messages` is the conversation (checkpointed per thread_id); the rest is per-task bookkeeping."""
from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]   # reducer: append / replace-by-id
    task_id: str                                           # one per API request
    steps: int                                             # tool rounds used in this task
    denials: list[dict[str, Any]]                          # permission verdicts that blocked a call
    actions: Annotated[list[dict[str, Any]], operator.add] # audit trail of tool outcomes (all tasks)
    pending_approval: dict[str, Any] | None                # set when a human must approve the next tool batch
    final_response: str | None
    stop_reason: str | None                                # None | "step_limit"
