"""Shared cached clients for LeaseLogic."""

from functools import lru_cache
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

from src.tools.embeddings import VectorStoreManager

load_dotenv()


@lru_cache(maxsize=8)
def get_vectorstore_manager(persist_directory: str = "./data/vector_stores") -> VectorStoreManager:
    """Return a cached VectorStoreManager instance for the given persist directory."""
    return VectorStoreManager(persist_directory=persist_directory)


@lru_cache(maxsize=16)
def get_llm(model: str, temperature: float = 0.0) -> ChatOpenAI:
    """Return a cached ChatOpenAI client for the given model and temperature."""
    return ChatOpenAI(model=model, temperature=temperature)


def clear_client_caches() -> None:
    """Clear all cached vector store manager and LLM clients."""
    get_vectorstore_manager.cache_clear()
    get_llm.cache_clear()
