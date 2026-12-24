from dotenv import load_dotenv

from src.chains.query_refiner import QueryRefiner
from src.chains.rag_chain import LeaseRAG
from src.utils.state import LeaseAnalysisState

load_dotenv()


def lease_agent_node(state: LeaseAnalysisState) -> dict:
    """
    Search user's lease directly once per outer supervisor pass.

    On first iteration: uses original/current query.
    On subsequent iterations (requery_count > 0): refines query once.
    Returns partial state updates.
    """
    original_query = state["user_query"]
    query = state.get("current_query", original_query)
    iteration = state.get("requery_count", 0) or 0

    updates = {}
    if iteration > 0:
        refiner = QueryRefiner()
        query = refiner.refine(
            query=original_query,
            iteration=iteration,
            failure_reason=state.get("requery_reasoning", ""),
        )
        updates["current_query"] = query

    lease_rag = LeaseRAG(collection_name=state["lease_collection_name"])
    result = lease_rag.run(query)

    updates.update({
        "lease_context": result["retrieved_docs"],
        "lease_finding": result["analysis"],
        "lease_retrieval_score": result["retrieval_score"],
    })
    return updates
