from dotenv import load_dotenv

from src.utils.clients import get_llm
from src.utils.prompts import (
    SYNTHESIS_COMPARISON_PROMPT,
    SYNTHESIS_LAW_ONLY_PROMPT,
    SYNTHESIS_LEASE_ONLY_PROMPT,
)
from src.utils.state import LeaseAnalysisState

load_dotenv()


def synthesis_agent_node(state: LeaseAnalysisState) -> dict:
    """
    Synthesize lease and law findings into the final answer.

    Defensively prefers best_snapshot if higher-graded than current state,
    uses cached smart LLM client, and returns partial state updates.
    """
    effective_state = dict(state)
    best_snapshot = state.get("best_snapshot")
    best_grade = state.get("best_quality_grade")
    current_grade = state.get("retrieval_quality_grade", 0)

    if (
        isinstance(best_snapshot, dict)
        and best_grade is not None
        and (current_grade is None or best_grade > current_grade)
    ):
        effective_state.update(best_snapshot)

    scope = effective_state.get("query_scope", "both")
    llm = get_llm("gpt-4o", temperature=0.3)

    if scope == "lease_only":
        synthesis_input = SYNTHESIS_LEASE_ONLY_PROMPT.format(
            user_query=effective_state["user_query"],
            lease_finding=effective_state.get("lease_finding") or "No lease information found.",
        )
    elif scope == "law_only":
        synthesis_input = SYNTHESIS_LAW_ONLY_PROMPT.format(
            user_query=effective_state["user_query"],
            law_finding=effective_state.get("law_finding") or "No law information found.",
            state=effective_state["state_location"].title(),
        )
    else:
        synthesis_input = SYNTHESIS_COMPARISON_PROMPT.format(
            user_query=effective_state["user_query"],
            lease_finding=effective_state.get("lease_finding") or "No lease information found.",
            law_finding=effective_state.get("law_finding") or "No law information found.",
            state=effective_state["state_location"].title(),
        )

    response = llm.invoke(synthesis_input)
    final_answer = response.content

    quality_grade = effective_state.get("retrieval_quality_grade", 0) or 0
    if quality_grade >= 8:
        confidence = "HIGH"
    elif quality_grade >= 6:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    return {
        "final_answer": final_answer,
        "confidence": confidence,
        "agent_logs": {
            "lease_score": effective_state.get("lease_retrieval_score", 0),
            "law_score": effective_state.get("law_retrieval_score", 0),
            "quality_grade": quality_grade,
            "iterations": state.get("requery_count", 1),
            "final_query": effective_state.get("current_query", effective_state["user_query"]),
        },
    }
