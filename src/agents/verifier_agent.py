import sys

from dotenv import load_dotenv

from src.chains.corrective_rag import RetrievalGrader
from src.utils.state import LeaseAnalysisState

load_dotenv()

MAX_ITERATIONS = 3


def _get_max_iterations() -> int:
    sup = sys.modules.get("src.agents.supervisor")
    if sup is not None and hasattr(sup, "MAX_ITERATIONS"):
        return sup.MAX_ITERATIONS
    return MAX_ITERATIONS


def verifier_agent_node(state: LeaseAnalysisState) -> dict:
    """
    Grade retrieval quality, track best iteration snapshot, and decide if requery is needed.

    When transitioning to synthesis (grade >= 7 or max iterations reached),
    merges the highest-graded iteration's snapshot back into the returned update dict.
    """
    scope = state.get("query_scope", "both")
    combined_docs = []

    if scope in ["lease_only", "both"] and state.get("lease_context"):
        combined_docs.extend(state["lease_context"])

    if scope in ["law_only", "both"] and state.get("law_context"):
        combined_docs.extend(state["law_context"])

    grader = RetrievalGrader()
    grade_result = grader.grade(
        query=state["user_query"],
        retrieved_docs=combined_docs,
    )

    grade = grade_result["grade"]
    reasoning = grade_result["reasoning"]
    needs_requery = grade < 7

    current_count = state.get("requery_count", 0) or 0
    next_count = current_count + 1

    current_snapshot = {
        "lease_context": state.get("lease_context"),
        "lease_finding": state.get("lease_finding"),
        "lease_retrieval_score": state.get("lease_retrieval_score"),
        "law_context": state.get("law_context"),
        "law_finding": state.get("law_finding"),
        "law_retrieval_score": state.get("law_retrieval_score"),
        "retrieval_quality_grade": grade,
        "requery_reasoning": reasoning,
        "current_query": state.get("current_query", state.get("user_query")),
    }

    prev_best = state.get("best_quality_grade")
    prev_snapshot = state.get("best_snapshot")
    if prev_snapshot is None or prev_best is None or grade > prev_best:
        best_grade = grade
        best_snapshot = current_snapshot
    else:
        best_grade = prev_best
        best_snapshot = prev_snapshot

    updates = {
        "retrieval_quality_grade": grade,
        "needs_requery": needs_requery,
        "requery_reasoning": reasoning,
        "requery_count": next_count,
        "best_quality_grade": best_grade,
        "best_snapshot": best_snapshot,
        "agent_logs": [f"Verifier: Grade {grade}/10, requery={needs_requery}, scope={scope}"],
    }

    if not needs_requery or next_count >= _get_max_iterations():
        updates.update(best_snapshot)

    return updates
