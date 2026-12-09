"""Shared dependencies handed to tool functions (keeps tools testable and stateless)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.config import Settings
from app.security.path_validator import PathValidator
from app.tools.applications.discovery import ApplicationIndex


@dataclass
class ToolContext:
    settings: Settings
    validator: PathValidator
    apps: ApplicationIndex

    def project_map(self) -> dict[str, Path]:
        return {name: Path(p) for name, p in self.settings.project_directories.items()}
