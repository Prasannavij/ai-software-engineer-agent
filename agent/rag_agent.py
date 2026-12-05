"""Semantic search over one target project.

Each project gets its own Chroma index under ``<data_dir>/index/<hash>``, so the
agent never indexes its own repository by accident and never writes index
files into the user's project. Indexing is incremental: a file is re-embedded
only when its content hash changes, and chunks of deleted files are removed.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from agent.config import get_settings
from agent.llm_gateway import LLMGateway
from rag.document_loader import Document, load_documents
from rag.retriever import Retriever, SearchResult


def index_dir_for(project_root: Path) -> Path:
    digest = hashlib.sha1(str(project_root.resolve()).lower().encode("utf-8")).hexdigest()[:16]
    return get_settings().data_dir / "index" / f"{project_root.name}-{digest}"


class RAGAgent:
    def __init__(
        self,
        project_root: str | Path,
        *,
        relevance_threshold: float = 0.6,
        retriever: Retriever | None = None,
        gateway: LLMGateway | None = None,
    ) -> None:
        if project_root is None:
            raise ValueError("RAGAgent needs the target project's root folder.")
        self.project_root = Path(project_root).resolve()
        if not self.project_root.is_dir():
            raise FileNotFoundError(f"Project folder does not exist: {self.project_root}")
        self.retriever = retriever or Retriever(persist_directory=index_dir_for(self.project_root))
        self.gateway = gateway or LLMGateway()
        self.relevance_threshold = relevance_threshold

    # --------------------------------------------------------------- indexing
    def sync_index(self) -> dict[str, int]:
        """Bring the index up to date with the files on disk."""
        store = self.retriever.vector_store
        documents = load_documents(self.project_root)
        current: dict[str, Document] = {}
        for document in documents:
            sha = hashlib.sha1(document.text.encode("utf-8")).hexdigest()
            current[document.metadata["source"]] = Document(
                id=document.id,
                text=document.text,
                metadata={
                    **document.metadata,
                    "source": str(Path(document.metadata["source"]).relative_to(self.project_root).as_posix()),
                    "sha": sha,
                },
            )
        indexed = store.sources() if hasattr(store, "sources") else {}
        wanted = {doc.metadata["source"]: doc for doc in current.values()}

        removed = 0
        for source in set(indexed) - set(wanted):
            store.delete_where_source(source)
            removed += 1

        changed = [doc for source, doc in wanted.items() if indexed.get(source) != doc.metadata["sha"]]
        for doc in changed:
            if doc.metadata["source"] in indexed and hasattr(store, "delete_where_source"):
                store.delete_where_source(doc.metadata["source"])
        chunks = 0
        if changed:
            relabelled = [Document(id=d.metadata["source"], text=d.text, metadata=d.metadata) for d in changed]
            chunks = self.retriever.index_documents(relabelled)
        return {"files": len(wanted), "updated": len(changed), "removed": removed, "chunks": chunks}

    # ----------------------------------------------------------------- search
    def search(self, query: str, top_k: int = 5) -> list[SearchResult]:
        self.sync_index()
        results = self.retriever.retrieve(query=query, top_k=top_k)
        return [result for result in results if result.distance <= self.relevance_threshold]

    def ask(self, question: str, top_k: int = 5) -> str:
        if not question or not question.strip():
            raise ValueError("question must not be empty")
        relevant = self.search(question, top_k=top_k)
        if not relevant:
            return "I couldn't find sufficiently relevant information in the indexed project files to answer this question."

        context = "\n\n".join(
            f"Source: {result.metadata.get('source', 'unknown')}\n{result.text}" for result in relevant
        )
        sources = list(dict.fromkeys(str(result.metadata.get("source", "unknown")) for result in relevant))
        answer = self.gateway.complete_text(
            "You answer questions about a software project using only the supplied context. "
            "Do not invent functions, files or features. Say clearly when the context does not contain the answer.",
            f"PROJECT CONTEXT:\n{context}\n\nQUESTION:\n{question}",
        )
        return f"{answer}\n\n--- Retrieved Sources ---\n" + "\n".join(f"- {source}" for source in sources)


__all__ = ["RAGAgent", "index_dir_for"]
