"""Factories for embedding and chat models.

Provider SDKs are imported lazily so that importing the app (and running the
test-suite) never requires OpenAI credentials, a running Ollama daemon or a
downloaded sentence-transformers model.
"""
from __future__ import annotations

from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel

from .config import Settings


def build_embeddings(settings: Settings) -> Embeddings:
    if settings.embeddings_provider == "huggingface":
        from langchain_huggingface import HuggingFaceEmbeddings

        return HuggingFaceEmbeddings(model_name=settings.hf_embed_model)
    if settings.embeddings_provider == "openai":
        from langchain_openai import OpenAIEmbeddings

        return OpenAIEmbeddings(model=settings.openai_embed_model)
    raise ValueError(f"Unsupported EMBEDDINGS_PROVIDER: {settings.embeddings_provider!r}")


def build_chat_model(settings: Settings) -> BaseChatModel:
    if settings.llm_provider == "ollama":
        from langchain_ollama import ChatOllama

        kwargs = {"model": settings.ollama_model, "temperature": 0}
        if settings.ollama_base_url:
            kwargs["base_url"] = settings.ollama_base_url
        return ChatOllama(**kwargs)
    if settings.llm_provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=settings.openai_chat_model, temperature=0)
    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.llm_provider!r}")
