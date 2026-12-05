"""A scripted stand-in for LLMGateway so the engine can be tested without Ollama."""

from __future__ import annotations

from collections import deque
from typing import Any

from agent.llm_gateway import LLMGatewayError, strip_code_fences


class FakeGateway:
    def __init__(self, actions=(), code=(), texts=(), plans=()) -> None:
        self.actions = deque(actions)
        self.code = deque(code)
        self.texts = deque(texts)
        self.plans = deque(plans)
        self.json_calls: list[dict] = []
        self.model = "fake"

    def complete_json(self, system: str, user: str, *, schema: Any = "json", validate=None, **_: Any) -> Any:
        self.json_calls.append({"system": system, "user": user})
        is_plan = isinstance(schema, dict) and bool({"steps", "files"} & set(schema.get("properties", {})))
        queue = self.plans if is_plan else self.actions
        if not queue:
            raise LLMGatewayError("script exhausted")
        value = queue.popleft()
        return validate(value) if validate else value

    def complete_code(self, system: str, user: str, **_: Any) -> str:
        if not self.code:
            raise LLMGatewayError("no scripted code left")
        return strip_code_fences(self.code.popleft())

    def complete_text(self, system: str, user: str, **_: Any) -> str:
        return self.texts.popleft() if self.texts else "- looks fine"
