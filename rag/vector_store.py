from pathlib import Path
from typing import Any

import chromadb

from rag.document_loader import Document


DB_PATH = Path(__file__).resolve().parent.parent / "chroma_db"  # legacy default; RAGAgent uses a per-project store
COLLECTION_NAME = "software_project_code"


class ChromaVectorStore:
    def __init__(
        self,
        collection_name: str = COLLECTION_NAME,
        persist_directory: str | Path = DB_PATH,
        client: Any | None = None,
    ) -> None:
        self.client = client or chromadb.PersistentClient(
            path=str(persist_directory)
        )
        self.collection = self.client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def add_documents(
        self,
        documents: list[Document],
        embeddings: list[list[float]],
    ) -> None:
        if len(documents) != len(embeddings):
            raise ValueError("Each document must have exactly one embedding.")
        if not documents:
            return

        self.collection.upsert(
            ids=[document.id for document in documents],
            documents=[document.text for document in documents],
            metadatas=[document.metadata for document in documents],
            embeddings=embeddings,
        )

    def search(self, embedding: list[float], n_results: int = 5) -> list[dict]:
        if n_results <= 0:
            raise ValueError("n_results must be greater than zero.")
        count = self.collection.count()
        if count == 0:
            return []

        response = self.collection.query(
            query_embeddings=[embedding],
            n_results=min(n_results, count),
            include=["documents", "metadatas", "distances"],
        )
        results: list[dict] = []
        ids = response["ids"][0]
        documents = response["documents"][0]
        metadatas = response["metadatas"][0]
        distances = response["distances"][0]
        for item_id, text, metadata, distance in zip(
            ids, documents, metadatas, distances
        ):
            if text is not None:
                results.append(
                    {
                        "id": item_id,
                        "text": text,
                        "metadata": metadata or {},
                        "distance": distance,
                    }
                )
        return results

    def delete_where_source(self, source: str) -> None:
        self.collection.delete(where={"source": source})

    def sources(self) -> dict[str, str]:
        """Map each indexed source path to the content hash it was indexed with."""
        result: dict[str, str] = {}
        if self.collection.count() == 0:
            return result
        data = self.collection.get(include=["metadatas"])
        for metadata in data.get("metadatas") or []:
            if metadata and "source" in metadata:
                result[str(metadata["source"])] = str(metadata.get("sha", ""))
        return result

    def count(self) -> int:
        return self.collection.count()
