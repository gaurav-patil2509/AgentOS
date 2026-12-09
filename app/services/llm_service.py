"""Provider-independent LLM construction (any OpenAI-compatible endpoint) and error mapping."""
from __future__ import annotations

import openai
from langchain_openai import ChatOpenAI

from app.config import Settings
from app.errors import AppError, LLMConfigError


def build_chat_model(settings: Settings) -> ChatOpenAI:
    issues = settings.llm_config_issues()
    if issues:
        raise LLMConfigError(issues)
    key = settings.llm_api_key.get_secret_value() or "not-needed"  # Ollama ignores the key but the client wants one
    return ChatOpenAI(
        model=settings.llm_model, base_url=settings.effective_base_url(), api_key=key,
        temperature=settings.llm_temperature, timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )


def map_llm_error(exc: Exception) -> AppError | None:
    """Translate provider SDK errors into clear API errors. Returns None if not an LLM error."""
    if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        return AppError(502, "llm_auth_failed", "The LLM provider rejected the credentials. Check LLM_API_KEY.")
    if isinstance(exc, openai.RateLimitError):
        return AppError(429, "llm_rate_limited", "The LLM provider rate-limited the request (or quota is exhausted).")
    if isinstance(exc, openai.NotFoundError):
        return AppError(502, "llm_model_not_found", "The LLM provider does not know this model or endpoint. "
                        "Check LLM_MODEL and LLM_BASE_URL.")
    if isinstance(exc, openai.APITimeoutError):
        return AppError(504, "llm_timeout", "The LLM provider timed out.")
    if isinstance(exc, openai.APIConnectionError):
        return AppError(503, "llm_unreachable", "Could not connect to the LLM provider. Check LLM_BASE_URL / network "
                        "(for Ollama: is it running?).")
    if isinstance(exc, openai.BadRequestError):
        return AppError(502, "llm_bad_request", "The LLM provider rejected the request - the model may not support "
                        f"tool calling. Detail: {getattr(exc, 'message', exc)}")
    if isinstance(exc, openai.APIStatusError):
        return AppError(502, "llm_provider_error", f"LLM provider error (HTTP {exc.status_code}).")
    return None
