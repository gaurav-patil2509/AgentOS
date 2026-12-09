"""Application-level errors that map cleanly to HTTP responses."""
from __future__ import annotations


class AppError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class LLMConfigError(AppError):
    def __init__(self, issues: list[str]) -> None:
        super().__init__(503, "llm_not_configured", "LLM is not configured: " + " ".join(issues))
