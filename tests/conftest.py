from __future__ import annotations

import os
from pathlib import Path

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import Settings
from app.security.path_validator import PathValidator
from app.security.permissions import PermissionManager
from app.tools.applications.discovery import ApplicationIndex
from app.tools.context import ToolContext
from app.tools.registry import ToolRegistry


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("LLM_", "ALLOWED_", "PROJECT_", "APP_")):
            monkeypatch.delenv(k, raising=False)


@pytest.fixture
def tree(tmp_path: Path):
    """tmp/allowed/{proj/{a.py,b.py,sub/c.py,README.md,.env}, other/notes.txt}  tmp/outside/secret.txt"""
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    (allowed / "proj" / "sub").mkdir(parents=True)
    (allowed / "other").mkdir()
    outside.mkdir()
    for rel in ("proj/a.py", "proj/b.py", "proj/sub/c.py", "proj/README.md", "proj/.env", "other/notes.txt"):
        (allowed / rel).write_text("x")
    (outside / "secret.txt").write_text("s")
    return allowed, outside


@pytest.fixture
def settings(tree):
    allowed, _ = tree
    return Settings(_env_file=None, allowed_directories=[str(allowed)],
                    project_directories={"Proj": str(allowed / "proj")},
                    launch_verify_timeout_seconds=0.2, agent_max_steps=3)


@pytest.fixture
def ctx(settings):
    return ToolContext(settings, PathValidator(settings.effective_allowed_directories()), ApplicationIndex(settings.app_mappings))


@pytest.fixture
def registry(ctx):
    return ToolRegistry(ctx, PermissionManager(2, 2))


class ScriptedChatModel(BaseChatModel):
    """Deterministic stand-in for the LLM: replays AIMessages in order (last one repeats)."""
    script: list = []
    calls: int = 0
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        msg = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        self.seen.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=msg.model_copy(update={"id": None}))])


def tool_call(_tool: str, _id: str = "c1", **args) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": _tool, "args": args, "id": _id}])
