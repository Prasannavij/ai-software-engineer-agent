"""Single access point for local Ollama models.

Small local models are unreliable in predictable ways: they time out, they
wrap code in Markdown fences, and they return JSON that does not parse or does
not match the shape that was asked for. This module absorbs those failures with
bounded retries so the rest of the agent can work with clean values, and raises
``LLMGatewayError`` when the model still cannot produce a usable answer.
Callers must handle that error; nothing here invents a fallback answer.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable

import ollama

from agent.config import get_settings

logger = logging.getLogger(__name__)


class LLMGatewayError(RuntimeError):
    """Raised when a local LLM request fails after bounded retries."""


_FENCE = re.compile(r"```[A-Za-z0-9_+.-]*[ \t]*\r?\n(.*?)```", re.DOTALL)


def strip_code_fences(text: str) -> str:
    """Return the code inside the largest Markdown fence, or the text itself."""
    text = text or ""
    blocks = _FENCE.findall(text)
    if blocks:
        return max(blocks, key=len).strip("\r\n").rstrip() + "\n"
    # Keep leading indentation: it matters when the text replaces lines inside a block.
    stripped = text.strip("\r\n").rstrip()
    # An unterminated opening fence: drop the fence line.
    if stripped.lstrip().startswith("```"):
        stripped = stripped.lstrip().split("\n", 1)[1] if "\n" in stripped else ""
        stripped = stripped.rstrip("`").rstrip()
    return stripped + "\n" if stripped.strip() else ""


def _message_content(response: Any) -> str:
    message = getattr(response, "message", None)
    if message is None and isinstance(response, dict):
        message = response.get("message")
    if message is None:
        return ""
    content = getattr(message, "content", None)
    if content is None and isinstance(message, dict):
        content = message.get("content")
    return content or ""


class LLMGateway:
    """Centralised access to a locally hosted Ollama chat model."""

    def __init__(
        self,
        model: str | None = None,
        *,
        host: str | None = None,
        timeout: int | None = None,
        max_retries: int | None = None,
        num_ctx: int | None = None,
        client: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.model = model or settings.model
        self.host = host or settings.ollama_host
        self.timeout = timeout if timeout is not None else settings.llm_timeout
        self.max_retries = max_retries if max_retries is not None else settings.llm_retries
        self.num_ctx = num_ctx or settings.num_ctx
        self._client = client

    # ------------------------------------------------------------------ basics
    def client(self) -> Any:
        if self._client is None:
            self._client = ollama.Client(host=self.host, timeout=self.timeout)
        return self._client

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        format: Any | None = None,
        tools: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
    ) -> Any:
        """Send one chat request, retrying transport failures.

        Returns the raw Ollama response. Raises ``LLMGatewayError`` once the
        retries are used up.
        """
        merged_options = {"num_ctx": self.num_ctx, **(options or {})}
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "options": merged_options}
        if format is not None:
            payload["format"] = format
        if tools is not None:
            payload["tools"] = tools

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.client().chat(**payload)
                logger.debug("LLM chat ok model=%s attempt=%s", self.model, attempt + 1)
                return response
            except Exception as exc:  # transport, timeout, model errors
                last_error = exc
                logger.warning("LLM chat failed model=%s attempt=%s: %s", self.model, attempt + 1, exc)
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))
        raise LLMGatewayError(f"LLM request failed for model '{self.model}': {last_error}") from last_error

    # ----------------------------------------------------------------- helpers
    def complete_text(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.2,
        num_predict: int | None = None,
    ) -> str:
        options: dict[str, Any] = {"temperature": temperature}
        if num_predict:
            options["num_predict"] = num_predict
        response = self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            options=options,
        )
        return _message_content(response)

    def complete_code(self, system: str, user: str, *, num_predict: int = 4096) -> str:
        """Ask for file contents as plain text and strip any Markdown fences."""
        return strip_code_fences(self.complete_text(system, user, num_predict=num_predict))

    def complete_json(
        self,
        system: str,
        user: str,
        *,
        schema: dict[str, Any] | str = "json",
        validate: Callable[[Any], Any] | None = None,
        attempts: int = 3,
        temperature: float = 0.1,
    ) -> Any:
        """Ask for JSON and keep asking until it parses and validates.

        ``validate`` receives the parsed value and returns the cleaned value or
        raises ``ValueError`` with a message the model can act on. Each failed
        attempt is fed back to the model so it can correct itself.
        """
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        last_problem = "no attempt made"
        for _ in range(max(1, attempts)):
            response = self.chat(messages, format=schema, options={"temperature": temperature})
            raw = _message_content(response)
            try:
                value = json.loads(raw)
                return validate(value) if validate else value
            except (json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
                last_problem = str(exc) or exc.__class__.__name__
                messages.append({"role": "assistant", "content": raw[:2000]})
                messages.append(
                    {
                        "role": "user",
                        "content": f"That reply was not usable: {last_problem}. Reply again with corrected JSON only.",
                    }
                )
        raise LLMGatewayError(f"Model '{self.model}' did not return valid JSON: {last_problem}")

    # ------------------------------------------------------------------ status
    def list_models(self) -> list[str]:
        try:
            listing = self.client().list()
        except Exception as exc:
            raise LLMGatewayError(f"Cannot reach Ollama at {self.host}: {exc}") from exc
        models = getattr(listing, "models", None)
        if models is None and isinstance(listing, dict):
            models = listing.get("models", [])
        names = []
        for item in models or []:
            name = getattr(item, "model", None) or (item.get("model") if isinstance(item, dict) else None)
            if name:
                names.append(name)
        return sorted(names)
