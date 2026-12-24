import json
import logging

import yaml
from dotenv import load_dotenv
from langchain_core.prompts import ChatPromptTemplate

from src.utils.clients import get_llm
from src.utils.prompts import CLASSIFIER_PROMPT
from src.utils.state import LeaseAnalysisState

load_dotenv()

logger = logging.getLogger(__name__)

# Load config
with open("config/config.yaml", "r") as f:
    config = yaml.safe_load(f)


def classifier_node(state: LeaseAnalysisState) -> dict:
    """
    Classify query intent to route to appropriate agents.

    Returns partial state dict with query_scope, classification_reasoning, and agent_logs.
    """
    llm = get_llm(config["models"]["fast_model"], temperature=0.0)
    prompt = ChatPromptTemplate.from_template(CLASSIFIER_PROMPT)
    chain = prompt | llm

    response = chain.invoke({"query": state["user_query"]})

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

        assert "category" in result, "Missing 'category' in response"
        assert "reasoning" in result, "Missing 'reasoning' in response"
        assert result["category"] in ["lease_only", "law_only", "both"], (
            f"Invalid category: {result['category']}"
        )

        return {
            "query_scope": result["category"],
            "classification_reasoning": result["reasoning"],
            "agent_logs": [f"Classifier: Scope={result['category']}"],
        }

    except (json.JSONDecodeError, AssertionError, KeyError) as e:
        logger.warning("Classification failed (%s); defaulting to 'both'.", e)
        return {
            "query_scope": "both",
            "classification_reasoning": "Classification failed, searching all sources for safety",
            "agent_logs": ["Classifier: Fallback to 'both'"],
        }
