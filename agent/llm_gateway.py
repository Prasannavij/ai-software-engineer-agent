from __future__ import annotations

import logging
from typing import Any

import ollama

logger = logging.getLogger(__name__)


class LLMGatewayError(RuntimeError):
    """Raised when a local LLM request fails after bounded retries."""


class LLMGateway:
    """Centralized access point for locally hosted Ollama calls."""

    def __init__(self, model: str, *, timeout: int = 300, max_retries: int = 2) -> None:
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        format: Any | None = None,
        tools: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                payload: dict[str, Any] = {
                    "model": self.model,
                    "messages": messages,
                }
                if format is not None:
                    payload["format"] = format
                if tools is not None:
                    payload["tools"] = tools
                if options is not None:
                    payload["options"] = options
                response = ollama.chat(**payload)
                logger.info("LLM chat succeeded via gateway for model=%s attempt=%s", self.model, attempt + 1)
                return response
            except Exception as exc:  # pragma: no cover - defensive logging path
                last_error = exc
                logger.warning(
                    "LLM chat failed for model=%s attempt=%s: %s",
                    self.model,
                    attempt + 1,
                    exc,
                    exc_info=True,
                )
                if attempt >= self.max_retries:
                    break
        raise LLMGatewayError(f"LLM request failed for model '{self.model}': {last_error}") from last_error

    def client(self) -> ollama.Client:
        return ollama.Client(timeout=self.timeout)
