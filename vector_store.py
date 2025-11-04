import os
from typing import Optional, List

from langchain_community.vectorstores import Chroma
from langchain_openai import OpenAIEmbeddings
from langchain_community.embeddings import HuggingFaceEmbeddings
from langchain_core.documents import Document


DEFAULT_PERSIST_DIR = os.getenv("VECTOR_PERSIST_DIR", "vector_store")


class VectorStoreManager:
    """Wrapper around Chroma to manage a persistent vector store.

    This class centralizes creation and reuse of embeddings + store,
    and exposes small helper methods for common actions.
    """

    def __init__(self, persist_directory: str = DEFAULT_PERSIST_DIR):
        self.persist_directory = persist_directory
        os.makedirs(self.persist_directory, exist_ok=True)
        provider = os.getenv("EMBEDDINGS_PROVIDER", "openai").lower()
        if provider == "huggingface":
            model_name = os.getenv("HF_EMBED_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
            self._embeddings = HuggingFaceEmbeddings(model_name=model_name)
        else:
            self._embeddings = OpenAIEmbeddings()
        self._db = Chroma(
            persist_directory=self.persist_directory,
            embedding_function=self._embeddings,
        )

    @property
    def db(self) -> Chroma:
        return self._db

    def add_documents(self, documents: List[Document]) -> int:
        if not documents:
            return 0
        self._db.add_documents(documents)
        return len(documents)
        # Chroma auto-persists when using persist_directory

    def as_retriever(self, k: int = 3):
        return self._db.as_retriever(search_kwargs={"k": k})

    def count(self) -> int:
        try:
            # Access underlying Chroma collection count if available
            return int(self._db._collection.count())  # type: ignore[attr-defined]
        except Exception:
            # Fallback: len of ids via get (may be heavy on big stores)
            try:
                ids = self._db._collection.get(include=["embeddings"]).get("ids", [])  # type: ignore[attr-defined]
                return len(ids)
            except Exception:
                return -1


# Module-level singleton used by the app
vector_store_manager = VectorStoreManager()

