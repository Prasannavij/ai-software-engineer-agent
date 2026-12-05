"""Runtime settings, read from environment variables.

Every setting has a default that works with a stock local Ollama install, so
nothing needs to be configured to get started. Override any of them with an
environment variable (or a ``.env`` file loaded by the API server):

    SAE_MODEL            chat model used by the agent          (qwen2.5:3b)
    SAE_EMBED_MODEL      embedding model used by RAG search    (nomic-embed-text)
    OLLAMA_HOST          Ollama server URL                     (http://127.0.0.1:11434)
    SAE_NUM_CTX          context window passed to Ollama       (8192)
    SAE_LLM_TIMEOUT      seconds before one LLM call times out (600)
    SAE_LLM_RETRIES      extra attempts after a failed call    (2)
    SAE_DATA_DIR         where runs, indexes and staging copies live
                         (<repo>/.agent_store)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    model: str
    embed_model: str
    ollama_host: str
    num_ctx: int
    llm_timeout: int
    llm_retries: int
    data_dir: Path


def get_settings() -> Settings:
    return Settings(
        model=os.environ.get("SAE_MODEL", "qwen2.5:3b").strip() or "qwen2.5:3b",
        embed_model=os.environ.get("SAE_EMBED_MODEL", "nomic-embed-text").strip() or "nomic-embed-text",
        ollama_host=os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip() or "http://127.0.0.1:11434",
        num_ctx=_int("SAE_NUM_CTX", 8192),
        llm_timeout=_int("SAE_LLM_TIMEOUT", 600),
        llm_retries=_int("SAE_LLM_RETRIES", 2),
        data_dir=Path(os.environ.get("SAE_DATA_DIR", "") or REPO_ROOT / ".agent_store").resolve(),
    )
