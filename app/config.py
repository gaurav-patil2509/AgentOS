"""Application configuration. Everything comes from environment variables / .env."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROVIDER_DEFAULT_URLS = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://localhost:11434/v1",
}


def _split_list(value: Any) -> Any:
    """Accept a JSON list or a ';'-separated string (Windows PATH style)."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            return json.loads(text)
        return [p.strip() for p in text.split(";") if p.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- general ---
    app_name: str = "Windows AI Computer Agent"
    app_version: str = "0.1.0-m1"
    log_level: str = "INFO"
    log_file: str = ""
    allowed_hosts: Annotated[list[str], NoDecode] = ["127.0.0.1", "localhost"]

    # --- LLM (provider independent, OpenAI-compatible) ---
    llm_provider: str = "openrouter"
    llm_base_url: str = "https://openrouter.ai/api/"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = "liquid/lfm-3-1.7b:free"
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2

    # --- filesystem policy ---
    # Empty => defaults (Desktop, Documents, Downloads, ~/Projects) resolved via Windows known folders.
    allowed_directories: Annotated[list[str], NoDecode] = []
    extra_blocked_patterns: Annotated[list[str], NoDecode] = []
    project_directories: dict[str, str] = {}

    # --- applications ---
    # {"vscode": {"path": "C:/.../Code.exe", "process_names": ["Code.exe"], "aliases": ["vs code"]}}
    app_mappings: dict[str, dict[str, Any]] = {}
    app_discovery_cache_seconds: int = 300
    launch_verify_timeout_seconds: float = 8.0

    # --- permissions ---
    enabled_max_permission_level: int = Field(default=2, ge=1, le=5)
    auto_approve_max_level: int = Field(default=2, ge=1, le=5)

    # --- agent ---
    agent_max_steps: int = Field(default=8, ge=1, le=30)
    agent_timeout_seconds: float = 120.0
    history_max_messages: int = 40

    @field_validator("allowed_directories", "extra_blocked_patterns", "allowed_hosts", mode="before")
    @classmethod
    def _parse_lists(cls, v: Any) -> Any:
        return _split_list(v)

    @field_validator("llm_provider")
    @classmethod
    def _norm_provider(cls, v: str) -> str:
        return v.strip().lower()

    # ---- derived helpers ----
    def effective_base_url(self) -> str:
        return (self.llm_base_url or PROVIDER_DEFAULT_URLS.get(self.llm_provider, "")).strip()

    def llm_config_issues(self) -> list[str]:
        issues: list[str] = []
        if not self.llm_model.strip():
            issues.append("LLM_MODEL is not set.")
        base = self.effective_base_url()
        if not base:
            issues.append(
                f"LLM_BASE_URL is not set and provider '{self.llm_provider}' has no default URL."
            )
        elif not base.startswith(("http://", "https://")):
            issues.append("LLM_BASE_URL must start with http:// or https://.")
        local = any(h in base for h in ("localhost", "127.0.0.1"))
        if not self.llm_api_key.get_secret_value() and not (self.llm_provider == "ollama" or local):
            issues.append("LLM_API_KEY is not set (required for non-local providers).")
        return issues

    def effective_allowed_directories(self) -> list[Path]:
        from app.tools.system.known_folders import default_allowed_directories

        if self.allowed_directories:
            return [Path(os.path.expandvars(os.path.expanduser(p))) for p in self.allowed_directories]
        return default_allowed_directories()


@lru_cache
def get_settings() -> Settings:
    return Settings()
