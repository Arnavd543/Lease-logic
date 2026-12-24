from functools import lru_cache

from dotenv import load_dotenv
from langgraph.graph import END, StateGraph

from src.agents.classifier_agent import classifier_node
from src.agents.law_agent import law_agent_node
from src.agents.lease_agent import lease_agent_node
from src.agents.synthesis_agent import synthesis_agent_node
from src.agents.verifier_agent import verifier_agent_node
from src.utils.state import LeaseAnalysisState

load_dotenv()

# CRITICAL: Maximum iterations to prevent infinite loops
MAX_ITERATIONS = 3


def route_after_classifier(state: LeaseAnalysisState) -> str:
    """Route to appropriate agent(s) based on query classification."""
    scope = state.get("query_scope", "both")

    if scope == "lease_only":
        return "lease_agent"
    elif scope == "law_only":
        return "law_agent"
    else:
        return "lease_agent"


def should_requery(state: LeaseAnalysisState) -> str:
    """
    Decide whether to requery (lease or law) or proceed to synthesis.

    Returns:
        "requery_law" - Loop back to law_agent when query_scope == "law_only"
        "requery_lease" - Loop back to lease_agent for "lease_only" or "both"
        "synthesize" - Proceed to final synthesis
    """
    current_iteration = state.get("requery_count", 0) or 0
    needs_requery = state.get("needs_requery", False)

    if current_iteration >= MAX_ITERATIONS:
        return "synthesize"

    if needs_requery:
        if state.get("query_scope") == "law_only":
            return "requery_law"
        return "requery_lease"

    return "synthesize"


def route_after_lease(state: LeaseAnalysisState) -> str:
    """Route after lease agent based on query scope."""
    scope = state.get("query_scope", "both")
    if scope == "lease_only":
        return "verifier"
    return "law_agent"


def build_graph():
    """Build and compile the LangGraph state machine for lease analysis."""
    graph = StateGraph(LeaseAnalysisState)

    graph.add_node("classifier", classifier_node)
    graph.add_node("lease_agent", lease_agent_node)
    graph.add_node("law_agent", law_agent_node)
    graph.add_node("verifier", verifier_agent_node)
    graph.add_node("synthesizer", synthesis_agent_node)

    graph.set_entry_point("classifier")

    graph.add_conditional_edges(
        "classifier",
        route_after_classifier,
        {
            "lease_agent": "lease_agent",
            "law_agent": "law_agent",
        },
    )

    graph.add_conditional_edges(
        "lease_agent",
        route_after_lease,
        {
            "law_agent": "law_agent",
            "verifier": "verifier",
        },
    )

    graph.add_edge("law_agent", "verifier")

    graph.add_conditional_edges(
        "verifier",
        should_requery,
        {
            "requery_lease": "lease_agent",
            "requery_law": "law_agent",
            "synthesize": "synthesizer",
        },
    )

    graph.add_edge("synthesizer", END)

    return graph.compile()


@lru_cache(maxsize=1)
def get_compiled_graph():
    """Return a cached compiled LangGraph application."""
    return build_graph()


def run_analysis(
    user_query: str,
    lease_collection_name: str,
    state_location: str = "california",
):
    """Run complete lease analysis using the compiled graph."""
    app = get_compiled_graph()

    initial_state = {
        "user_query": user_query,
        "current_query": user_query,
        "lease_collection_name": lease_collection_name,
        "state_location": state_location,
        "requery_count": 0,
        "needs_requery": False,
        "best_quality_grade": -1,
        "best_snapshot": None,
    }

    return app.invoke(initial_state)
