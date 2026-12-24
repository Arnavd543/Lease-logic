"""
Query Refiner - Improves search queries for better retrieval.

Used in corrective RAG to refine queries when initial retrieval
quality is insufficient. Uses different strategies based on iteration.
"""

import logging
from typing import Any, Optional

from dotenv import load_dotenv
from langchain_core.prompts import ChatPromptTemplate

from src.utils.clients import get_llm

load_dotenv()

logger = logging.getLogger(__name__)


class QueryRefiner:
    """Refines queries to improve retrieval quality."""

    def __init__(self, llm: Optional[Any] = None):
        """Initialize query refiner with shared LLM client."""
        self.llm = (
            llm
            if llm is not None
            else get_llm("gpt-4o-mini", temperature=0.3)
        )

        self.prompt = ChatPromptTemplate.from_template("""
You are refining a search query that didn't retrieve good results.

Original query: {original_query}
Current iteration: {iteration}
Why previous search failed: {failure_reason}

Refine the query based on the iteration number:

**Iteration 1 strategy**: Add specific legal/lease keywords
- Add terms like "clause", "section", "provision", "Civil Code"
- Be more specific about what's being asked

**Iteration 2 strategy**: Simplify to core concept
- Remove unnecessary words
- Focus on the main topic (e.g., "late fee", "security deposit")
- Use synonyms

**Iteration 3+ strategy**: Completely rephrase
- Ask the question differently
- Use alternative terminology
- Focus on the outcome/impact

Examples:
Original: "What does California law say about maximum security deposits?"
Iteration 1: "California Civil Code security deposit maximum limit residential lease"
Iteration 2: "security deposit maximum California"
Iteration 3: "how much can landlord charge deposit California"

Return ONLY the refined query as a single line, no explanation.

Refined query:""")

    def refine(
        self,
        query: str,
        iteration: int,
        failure_reason: str = "",
    ) -> str:
        """Refine query based on iteration and failure reason."""
        if iteration == 0:
            return query

        try:
            response = self.llm.invoke(
                self.prompt.format(
                    original_query=query,
                    iteration=iteration,
                    failure_reason=failure_reason or "Retrieved documents not relevant",
                )
            )
            refined = response.content.strip()
            if not refined or len(refined) > 200:
                return self._heuristic_refine(query, iteration)
            return refined

        except Exception as e:
            logger.warning("Query refinement failed: %s", e)
            return self._heuristic_refine(query, iteration)

    def _heuristic_refine(self, query: str, iteration: int) -> str:
        """Fallback heuristic refinement if LLM fails."""
        if iteration == 1:
            keywords = ["clause", "provision", "section", "law"]
            for kw in keywords:
                if kw.lower() not in query.lower():
                    return f"{query} {kw}"
            return query

        if iteration == 2:
            words = query.split()
            stop_words = {"the", "what", "does", "about", "can", "my", "is", "are", "this", "that"}
            key_words = [w for w in words if len(w) > 3 and w.lower() not in stop_words]
            return " ".join(key_words[:5])

        return query
