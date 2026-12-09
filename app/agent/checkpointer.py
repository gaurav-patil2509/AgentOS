"""Checkpointer factory. Milestone 1: in-memory (conversation survives across requests while the server runs).
Milestone 7 swaps this for SQLite without touching the graph."""
from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver

from app.config import Settings


def create_checkpointer(settings: Settings) -> MemorySaver:
    return MemorySaver()
