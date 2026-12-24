from typing import Any, Dict, List, Optional

import yaml
from langchain_core.prompts import ChatPromptTemplate

from src.utils.clients import get_llm, get_vectorstore_manager
from src.utils.prompts import LAW_ANALYZER_PROMPT, LEASE_ANALYZER_PROMPT

# Load config
with open("config/config.yaml", "r") as f:
    config = yaml.safe_load(f)


class LeaseRAG:
    """RAG chain for analyzing lease documents."""

    def __init__(
        self,
        collection_name: str,
        vsm: Optional[Any] = None,
        llm: Optional[Any] = None,
    ):
        """
        Initialize lease RAG chain.

        Args:
            collection_name: ChromaDB collection name for user's lease
            vsm: Optional VectorStoreManager override
            llm: Optional LLM override
        """
        self.vsm = vsm if vsm is not None else get_vectorstore_manager()
        self.collection_name = collection_name
        self.llm = (
            llm
            if llm is not None
            else get_llm(config["models"]["fast_model"], temperature=0.0)
        )
        self.retrieval_k = config["rag"]["retrieval_k"]

    def retrieve(self, query: str, k: int = None) -> List[Dict]:
        """Retrieve relevant lease chunks."""
        if k is None:
            k = self.retrieval_k

        return self.vsm.search_lease(
            query,
            collection_name=self.collection_name,
            k=k,
        )

    def analyze(self, query: str, retrieved_docs: List[Dict]) -> str:
        """Analyze retrieved lease documents to answer query."""
        if not retrieved_docs:
            return "No relevant clauses were retrieved from the lease document for this query."

        context_str = "\n\n".join([
            f"[Section: {doc['metadata'].get('section', 'unknown')}]\n{doc['text']}"
            for doc in retrieved_docs
        ])

        prompt = ChatPromptTemplate.from_template(LEASE_ANALYZER_PROMPT)
        chain = prompt | self.llm
        response = chain.invoke({
            "context": context_str,
            "question": query,
        })
        return response.content

    def run(self, query: str) -> Dict:
        """Full RAG pipeline: retrieve + analyze."""
        docs = self.retrieve(query)
        analysis = self.analyze(query, docs)
        avg_score = sum(d["score"] for d in docs) / len(docs) if docs else 0.0

        return {
            "retrieved_docs": docs,
            "analysis": analysis,
            "retrieval_score": avg_score,
        }


class LawRAG:
    """RAG chain for analyzing state law."""

    def __init__(
        self,
        state: str = "california",
        vsm: Optional[Any] = None,
        llm: Optional[Any] = None,
    ):
        """
        Initialize law RAG chain.

        Args:
            state: State whose laws to search
            vsm: Optional VectorStoreManager override
            llm: Optional LLM override
        """
        self.vsm = vsm if vsm is not None else get_vectorstore_manager()
        self.state = state
        self.collection_name = f"{state}_laws"
        self.llm = (
            llm
            if llm is not None
            else get_llm(config["models"]["fast_model"], temperature=0.0)
        )
        self.retrieval_k = 3

    def retrieve(self, query: str, k: int = None) -> List[Dict]:
        """Retrieve relevant law sections."""
        if k is None:
            k = self.retrieval_k

        return self.vsm.search_lease(
            query,
            collection_name=self.collection_name,
            k=k,
        )

    def analyze(self, query: str, retrieved_laws: List[Dict]) -> str:
        """Analyze retrieved laws."""
        if not retrieved_laws:
            state_name = self.state.replace("_", " ").title()
            return f"No relevant {state_name} or federal law sections were retrieved for this query."

        formatted_docs = []
        for doc in retrieved_laws:
            metadata = doc["metadata"]
            jurisdiction = metadata.get("jurisdiction", "state")

            if jurisdiction == "federal":
                header = f"[Federal Law - {metadata.get('title', 'Untitled')}]"
            else:
                section = metadata.get("section", "unknown")
                title = metadata.get("title", "Untitled")
                header = f"[{self.state.title()} Law §{section}: {title}]"

            formatted_docs.append(f"{header}\n{doc['text']}")

        context_str = "\n\n".join(formatted_docs)

        prompt = ChatPromptTemplate.from_template(LAW_ANALYZER_PROMPT)
        chain = prompt | self.llm
        response = chain.invoke({
            "state": self.state.title(),
            "context": context_str,
            "question": query,
        })
        return response.content

    def run(self, query: str) -> Dict:
        """Full law RAG pipeline."""
        docs = self.retrieve(query)
        analysis = self.analyze(query, docs)
        avg_score = sum(d["score"] for d in docs) / len(docs) if docs else 0.0

        return {
            "retrieved_docs": docs,
            "analysis": analysis,
            "retrieval_score": avg_score,
        }
