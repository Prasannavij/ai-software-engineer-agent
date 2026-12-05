from collections.abc import Callable

import ollama

from agent.config import get_settings

EmbeddingFunction = Callable[[list[str]], list[list[float]]]


def _client() -> ollama.Client:
    settings = get_settings()
    return ollama.Client(host=settings.ollama_host, timeout=settings.llm_timeout)


def generate_embeddings(texts: list[str]) -> list[list[float]]:
    """Convert text chunks into embeddings with the configured Ollama model."""
    if not texts:
        return []
    response = _client().embed(model=get_settings().embed_model, input=texts)
    return list(response.embeddings)


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Batch embedding interface used by the retriever."""
    return generate_embeddings(texts)
