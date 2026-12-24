import ipaddress
import os
import re
from typing import Any, Dict, List, Optional

import chromadb
from chromadb.config import Settings
from chromadb.errors import NotFoundError
from dotenv import load_dotenv
from langchain_chroma import Chroma
from langchain_openai import OpenAIEmbeddings

load_dotenv()

_COLLECTION_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{1,61}[a-zA-Z0-9]$")


def validate_collection_name(collection_name: str) -> str:
    """Validate ChromaDB collection name rules (3-63 chars, no '..', not an IPv4)."""
    if not isinstance(collection_name, str):
        raise ValueError("Collection name must be a string.")
    if not (3 <= len(collection_name) <= 63):
        raise ValueError(
            f"Invalid collection name '{collection_name}': length must be between 3 and 63 characters."
        )
    if ".." in collection_name:
        raise ValueError(
            f"Invalid collection name '{collection_name}': must not contain '..'."
        )
    if not _COLLECTION_NAME_RE.match(collection_name):
        raise ValueError(
            f"Invalid collection name '{collection_name}': must start/end with alphanumeric "
            "and contain only [a-zA-Z0-9._-]."
        )

    is_ipv4 = False
    try:
        ip_obj = ipaddress.ip_address(collection_name)
        is_ipv4 = isinstance(ip_obj, ipaddress.IPv4Address)
    except ValueError:
        is_ipv4 = False
    if is_ipv4:
        raise ValueError(
            f"Invalid collection name '{collection_name}': must not be an IPv4 address."
        )

    return collection_name


def distance_to_similarity(distance: float, space: str = "l2") -> float:
    """Convert raw Chroma distance to a normalized [0.0, 1.0] similarity score."""
    dist = float(distance)
    if space in ("cosine", "ip"):
        similarity = 1.0 - dist
    else:
        similarity = 1.0 - (dist / 2.0)
    return max(0.0, min(1.0, similarity))


class VectorStoreManager:
    """Manages persistent ChromaDB vector stores for leases and laws."""

    DEFAULT_LAW_STATES = ["california", "new_york", "texas", "florida"]

    def __init__(
        self,
        persist_directory: str = "./data/vector_stores",
        embeddings: Optional[Any] = None,
    ):
        """
        Initialize vector store manager.

        Args:
            persist_directory: Where to save ChromaDB collections
            embeddings: Optional embeddings implementation (defaults lazily to OpenAIEmbeddings)
        """
        self.persist_directory = persist_directory
        os.makedirs(persist_directory, exist_ok=True)
        self._embeddings = embeddings

        self.chroma_client = chromadb.PersistentClient(
            path=persist_directory,
            settings=Settings(anonymized_telemetry=False),
        )

    @property
    def embeddings(self) -> Any:
        """Lazily initialize OpenAIEmbeddings only when first accessed."""
        if self._embeddings is None:
            self._embeddings = OpenAIEmbeddings(
                model="text-embedding-3-small"
            )
        return self._embeddings

    @embeddings.setter
    def embeddings(self, value: Any) -> None:
        self._embeddings = value

    def create_lease_vectorstore(
        self,
        chunks: List[Dict],
        collection_name: str = "lease_documents",
    ) -> Chroma:
        """
        Create vector store from processed lease chunks.

        Deletes any existing collection with the same name first so re-indexing
        never duplicates chunks.
        """
        validate_collection_name(collection_name)
        if not chunks:
            raise ValueError("Cannot create vector store from empty chunks list.")

        texts = [chunk["text"] for chunk in chunks]
        metadatas = [chunk["metadata"] for chunk in chunks]

        self.delete_collection(collection_name)

        vectorstore = Chroma.from_texts(
            texts=texts,
            embedding=self.embeddings,
            metadatas=metadatas,
            collection_name=collection_name,
            client=self.chroma_client,
        )
        return vectorstore

    def load_vectorstore(self, collection_name: str) -> Chroma:
        """
        Load existing non-empty vector store from disk without auto-creating it.
        """
        validate_collection_name(collection_name)
        try:
            col = self.chroma_client.get_collection(name=collection_name)
        except (NotFoundError, ValueError) as exc:
            raise ValueError(f"Collection '{collection_name}' does not exist.") from exc

        if col.count() == 0:
            raise ValueError(f"Collection '{collection_name}' is empty.")

        return Chroma(
            collection_name=collection_name,
            embedding_function=self.embeddings,
            client=self.chroma_client,
            create_collection_if_not_exists=False,
        )

    def search_lease(
        self,
        query: str,
        collection_name: str = "lease_documents",
        k: int = 5,
        filter_metadata: Optional[Dict] = None,
    ) -> List[Dict]:
        """
        Search lease or law documents with optional metadata filtering.

        Returns list of dicts with 'text', 'metadata', 'score' (0-1 similarity),
        and 'distance' (raw Chroma distance).
        """
        vectorstore = self.load_vectorstore(collection_name)

        if filter_metadata:
            results = vectorstore.similarity_search_with_score(
                query, k=k, filter=filter_metadata
            )
        else:
            results = vectorstore.similarity_search_with_score(query, k=k)

        space = (vectorstore._collection.metadata or {}).get("hnsw:space", "l2")

        formatted_results = []
        for doc, raw_dist in results:
            formatted_results.append({
                "text": doc.page_content,
                "metadata": doc.metadata,
                "score": distance_to_similarity(raw_dist, space=space),
                "distance": float(raw_dist),
            })

        return formatted_results

    def delete_collection(self, collection_name: str) -> bool:
        """Delete a collection from ChromaDB. Returns True if deleted, False if missing."""
        validate_collection_name(collection_name)
        try:
            self.chroma_client.delete_collection(collection_name)
            return True
        except (NotFoundError, ValueError):
            return False

    def collection_exists(
        self,
        collection_name: str,
        require_non_empty: bool = False,
    ) -> bool:
        """Return True if collection exists (and is non-empty when requested)."""
        validate_collection_name(collection_name)
        try:
            col = self.chroma_client.get_collection(name=collection_name)
        except (NotFoundError, ValueError):
            return False

        if require_non_empty:
            return col.count() > 0
        return True

    def get_available_law_states(
        self,
        candidate_states: Optional[List[str]] = None,
    ) -> List[str]:
        """Return candidate states whose '<state>_laws' collection exists and is non-empty."""
        states = candidate_states if candidate_states is not None else self.DEFAULT_LAW_STATES
        available: List[str] = []
        for state in states:
            collection_name = f"{state}_laws"
            try:
                if self.collection_exists(collection_name, require_non_empty=True):
                    available.append(state)
            except ValueError:
                continue
        return available
