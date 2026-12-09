from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from app.config import Settings
from app.security.permissions import PermissionManager
from app.services.execution_service import AgentService
from app.tools.context import ToolContext
from app.tools.registry import ToolRegistry


@dataclass
class Container:
    settings: Settings
    ctx: ToolContext
    permissions: PermissionManager
    registry: ToolRegistry
    agent: AgentService


def get_container(request: Request) -> Container:
    return request.app.state.container
