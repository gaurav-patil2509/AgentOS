from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import agent, chat, system, tasks
from app.api.deps import Container
from app.config import Settings, get_settings
from app.errors import AppError
from app.logging_config import configure_logging
from app.security.path_validator import PathValidator
from app.security.permissions import PermissionManager
from app.services.execution_service import AgentService
from app.tools.applications.discovery import ApplicationIndex
from app.tools.context import ToolContext
from app.tools.registry import ToolRegistry

log = logging.getLogger("app")


def build_container(settings: Settings, agent_service: AgentService | None = None) -> Container:
    validator = PathValidator(settings.effective_allowed_directories(), settings.extra_blocked_patterns)
    ctx = ToolContext(settings, validator, ApplicationIndex(settings.app_mappings, settings.app_discovery_cache_seconds))
    permissions = PermissionManager(settings.enabled_max_permission_level, settings.auto_approve_max_level)
    registry = ToolRegistry(ctx, permissions)
    return Container(settings, ctx, permissions, registry, agent_service or AgentService(settings, registry, permissions))


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(settings.log_level, settings.log_file)
        app.state.container = container or build_container(settings)
        c: Container = app.state.container
        for root in c.ctx.validator.allowed_roots:
            if not root.exists():
                log.warning("Approved directory does not exist: %s", root)
        if issues := settings.llm_config_issues():
            log.warning("LLM not configured: %s", " ".join(issues))
        log.info("Ready: %d tools, approved dirs: %s", len(c.registry.specs), [str(p) for p in c.ctx.validator.allowed_roots])
        yield

    app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan,
                  description="Local Windows computer-control agent (LangGraph). Milestone 2: applications, folders, filesystem read/search/write (writes need approval).")
    # Mitigates DNS-rebinding attacks against a local server that can launch programs.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.code, "message": exc.message})

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.exception("Unhandled error")
        return JSONResponse(status_code=500, content={"error": "internal_error", "message": "Unexpected server error."})

    for r in (system.router, agent.router, tasks.router, chat.router):
        app.include_router(r)
    return app


app = create_app()
