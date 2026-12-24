from dotenv import load_dotenv

from src.chains.query_refiner import QueryRefiner
from src.chains.rag_chain import LawRAG
from src.utils.state import LeaseAnalysisState

load_dotenv()


def law_agent_node(state: LeaseAnalysisState) -> dict:
    """
    Search state/federal laws directly once per outer supervisor pass.

    On iteration > 0: refines query ONLY when query_scope == "law_only"
    (for "both", reuses current_query already refined by lease_agent_node).
    Returns partial state updates.
    """
    original_query = state["user_query"]
    query = state.get("current_query", original_query)
    iteration = state.get("requery_count", 0) or 0
    scope = state.get("query_scope", "both")

    updates = {}
    if iteration > 0 and scope == "law_only":
        refiner = QueryRefiner()
        query = refiner.refine(
            query=original_query,
            iteration=iteration,
            failure_reason=state.get("requery_reasoning", ""),
        )
        updates["current_query"] = query

    law_rag = LawRAG(state=state["state_location"])
    result = law_rag.run(query)

    updates.update({
        "law_context": result["retrieved_docs"],
        "law_finding": result["analysis"],
        "law_retrieval_score": result["retrieval_score"],
    })
    return updates
