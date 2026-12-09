from __future__ import annotations

import platform
import sys
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Query

from app.api.deps import Container, get_container
from app.tools.system import system_info as S

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health", summary="Liveness check")
def health(c: Container = Depends(get_container)) -> dict:
    return {"status": "ok", "version": c.settings.app_version, "platform": sys.platform}


@router.get("/tools", summary="Registered tools and their permission levels")
def tools(c: Container = Depends(get_container)) -> dict:
    return {"tools": c.registry.describe()}


@router.get("/system/applications", summary="Discoverable applications")
def applications(query: str | None = None, limit: int = Query(100, ge=1, le=500), refresh: bool = False,
                 c: Container = Depends(get_container)) -> dict:
    rows = c.ctx.apps.list_apps(query, limit, refresh)
    return {"count": len(rows), "applications": rows}


@router.get("/system/projects", summary="Configured project folders")
def projects(c: Container = Depends(get_container)) -> dict:
    return S.list_configured_projects(c.ctx).to_dict()["data"]


@router.get("/system/permissions", summary="Permission levels, approved directories and blocklists")
def permissions(c: Container = Depends(get_container)) -> dict:
    return {"levels": c.permissions.describe(), **c.ctx.validator.describe()}


@router.get("/system/status", summary="Runtime status (never exposes secrets)")
def status(c: Container = Depends(get_container)) -> dict:
    s = c.settings
    issues = s.llm_config_issues()
    host = urlparse(s.effective_base_url()).netloc
    return {
        "version": s.app_version, "platform": platform.platform(), "python": sys.version.split()[0],
        "windows": sys.platform == "win32",
        "llm": {"provider": s.llm_provider, "model": s.llm_model or None, "endpoint_host": host or None,
                "configured": not issues, "issues": issues},
        "tools_registered": len(c.registry.specs),
        "applications_indexed": len(c.ctx.apps.entries()),
        "approved_directories": [str(p) for p in c.ctx.validator.allowed_roots],
        "projects_configured": len(s.project_directories),
    }
