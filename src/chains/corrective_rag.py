import json
import logging
from typing import Any, Dict, List, Optional

import yaml
from langchain_core.prompts import ChatPromptTemplate

from src.utils.clients import get_llm
from src.utils.prompts import QUERY_REFINEMENT_PROMPT, RETRIEVAL_GRADER_PROMPT

logger = logging.getLogger(__name__)

# Load config
with open("config/config.yaml", "r") as f:
    config = yaml.safe_load(f)


class RetrievalGrader:
    """Grades quality of retrieved documents."""

    def __init__(self, llm: Optional[Any] = None):
        """Initialize grader with fast model."""
        self.llm = (
            llm
            if llm is not None
            else get_llm(config["models"]["fast_model"], temperature=0.0)
        )

    def grade(self, query: str, retrieved_docs: List[Dict]) -> Dict:
        """
        Grade retrieval quality on 0-10 scale.

        Returns:
            {"grade": int (0-10), "reasoning": str, "needs_requery": bool}
        """
        docs_str = self._format_docs_for_grading(retrieved_docs)
        prompt = ChatPromptTemplate.from_template(RETRIEVAL_GRADER_PROMPT)
        chain = prompt | self.llm

        response = chain.invoke({
            "query": query,
            "documents": docs_str,
        })

        try:
            raw_content = response.content.strip()
            if raw_content.startswith("```"):
                lines = raw_content.splitlines()
                if lines and lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                raw_content = "\n".join(lines).strip()

            result = json.loads(raw_content)

            assert "grade" in result, "Missing 'grade' in response"
            assert "reasoning" in result, "Missing 'reasoning' in response"
            assert "needs_requery" in result, "Missing 'needs_requery' in response"

            result["grade"] = max(0, min(10, int(result["grade"])))
            result["needs_requery"] = bool(result["needs_requery"])
            return result

        except (json.JSONDecodeError, AssertionError, ValueError, TypeError) as e:
            logger.warning("Grader returned invalid JSON: %s", e)
            return {
                "grade": 5,
                "reasoning": "Unable to parse grader response - assuming medium quality",
                "needs_requery": False,
            }

    def _format_docs_for_grading(self, docs: List[Dict], max_chars: int = 2000) -> str:
        """Format documents for grading prompt with normalized similarity score."""
        formatted = []

        for i, doc in enumerate(docs[:10], 1):
            metadata = doc.get("metadata", {})
            text = doc["text"]

            if len(text) > 400:
                text = text[:400] + "..."

            raw_score = doc.get("score")
            if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
                score_str = f"{float(raw_score):.2f}"
            else:
                score_str = "N/A"

            doc_str = (
                f"Document {i}:\n"
                f"Source: {metadata.get('section', 'unknown')}\n"
                f"Similarity score (0-1, higher is better): {score_str}\n"
                f"Content: {text}\n"
            )
            formatted.append(doc_str)

        result = "\n\n".join(formatted)
        if len(result) > max_chars:
            result = result[:max_chars] + "\n\n[Additional documents truncated...]"
        return result


class QueryRefiner:
    """Refines queries for better retrieval."""

    def __init__(self, llm: Optional[Any] = None):
        """Initialize refiner."""
        self.llm = (
            llm
            if llm is not None
            else get_llm(config["models"]["fast_model"], temperature=0.3)
        )

    def refine(self, original_query: str, issue: str, iteration: int) -> str:
        """Refine query based on retrieval issue."""
        if iteration == 1:
            return self._heuristic_refinement_1(original_query)
        elif iteration == 2:
            return self._heuristic_refinement_2(original_query)
        else:
            return self._llm_refinement(original_query, issue, iteration)

    def _heuristic_refinement_1(self, query: str) -> str:
        """First refinement: Add legal keywords."""
        expansions = {
            "late fee": "late fee late payment penalty charges",
            "entry": "entry access landlord entry notice",
            "deposit": "security deposit refund return",
            "rent": "rent rental payment monthly",
            "break lease": "early termination breach lease",
            "eviction": "eviction termination notice unlawful detainer",
        }
        query_lower = query.lower()
        for key, expansion in expansions.items():
            if key in query_lower:
                return expansion
        return f"{query} terms conditions clause"

    def _heuristic_refinement_2(self, query: str) -> str:
        """Second refinement: Simplify to core concept."""
        key_terms = {
            "late fee": "late fee",
            "entry": "entry",
            "deposit": "deposit",
            "rent": "rent",
            "pets": "pets",
            "utilities": "utilities",
            "maintenance": "maintenance repair",
        }
        query_lower = query.lower()
        for key, simplified in key_terms.items():
            if key in query_lower:
                return simplified
        return query

    def _llm_refinement(self, original_query: str, issue: str, iteration: int) -> str:
        """Use LLM to refine query."""
        prompt = ChatPromptTemplate.from_template(QUERY_REFINEMENT_PROMPT)
        chain = prompt | self.llm

        response = chain.invoke({
            "original_query": original_query,
            "failure_reason": issue,
            "iteration": iteration,
        })
        return response.content.strip()


class CorrectiveRAG:
    """RAG with iterative refinement based on quality grading."""

    def __init__(
        self,
        base_rag: Any,
        max_iterations: Optional[int] = None,
        skip_grading: bool = False,
        grader: Optional[RetrievalGrader] = None,
        refiner: Optional[QueryRefiner] = None,
    ):
        """
        Initialize corrective RAG.

        Args:
            base_rag: Underlying RAG chain (LeaseRAG or LawRAG)
            max_iterations: Max requery attempts (clamped to >= 1)
            skip_grading: When True, run base_rag once without grading/refining
            grader: Optional RetrievalGrader instance
            refiner: Optional QueryRefiner instance
        """
        self.base_rag = base_rag
        self.skip_grading = skip_grading
        self._grader = grader
        self._refiner = refiner

        if max_iterations is None:
            max_iterations = config["rag"]["max_requery_iterations"]
        self.max_iterations = max(1, int(max_iterations))
        self.quality_threshold = config["rag"]["confidence_threshold"]

    @property
    def grader(self) -> RetrievalGrader:
        if self._grader is None:
            self._grader = RetrievalGrader()
        return self._grader

    @property
    def refiner(self) -> QueryRefiner:
        if self._refiner is None:
            self._refiner = QueryRefiner()
        return self._refiner

    def run(self, query: str, verbose: bool = True) -> Dict:
        """Run RAG with optional corrective grading/refinement loop."""
        if self.skip_grading:
            result = dict(self.base_rag.run(query))
            result.setdefault("quality_grade", None)
            result.setdefault("grading_reasoning", "Grading skipped")
            result.setdefault("iterations", 1)
            return result

        iteration = 0
        current_query = query
        best_result: Optional[Dict] = None
        best_grade = -1

        while iteration < self.max_iterations:
            result = self.base_rag.run(current_query)
            grade_result = self.grader.grade(query, result["retrieved_docs"])

            if best_result is None or grade_result["grade"] > best_grade:
                best_grade = grade_result["grade"]
                best_result = dict(result)
                best_result["quality_grade"] = grade_result["grade"]
                best_result["grading_reasoning"] = grade_result["reasoning"]
                best_result["iterations"] = iteration + 1

            if grade_result["grade"] >= self.quality_threshold:
                return best_result

            if grade_result.get("needs_requery") and iteration < self.max_iterations - 1:
                current_query = self.refiner.refine(
                    query,
                    grade_result["reasoning"],
                    iteration + 1,
                )
                iteration += 1
            else:
                break

        if best_result is None:
            return {
                "retrieved_docs": [],
                "analysis": "No retrieval results could be obtained.",
                "retrieval_score": 0.0,
                "quality_grade": 0,
                "grading_reasoning": "No retrieval iterations completed.",
                "iterations": 0,
            }

        return best_result
