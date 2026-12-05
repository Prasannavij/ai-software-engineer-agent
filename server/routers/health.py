from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter

from agent.config import get_settings
from agent.llm_gateway import LLMGateway, LLMGatewayError
from server.schemas import Health

router = APIRouter(tags=["health"])

_EMBEDDING_HINTS = ("embed", "minilm", "bge-")


@router.get("/health", response_model=Health)
def health() -> Health:
    """Is Ollama reachable, and is the configured model pulled?"""
    settings = get_settings()
    try:
        models = LLMGateway().list_models()
        ollama = {"ok": True, "models": models}
    except LLMGatewayError as error:
        models = []
        ollama = {"ok": False, "models": [], "error": str(error)}
    return Health(
        ollama=ollama,
        chat_models=[m for m in models if not any(hint in m for hint in _EMBEDDING_HINTS)],
        default_model=settings.model,
        model_available=any(m == settings.model or m.split(":")[0] == settings.model for m in models),
        embed_model=settings.embed_model,
        home=str(Path.home()),
    )
