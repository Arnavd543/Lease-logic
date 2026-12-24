import logging
import os
import tempfile
import uuid

import streamlit as st

from src.agents.supervisor import run_analysis
from src.tools.pdf_processor import LeaseDocumentProcessor
from src.utils.clients import get_vectorstore_manager

logger = logging.getLogger(__name__)

# Page config
st.set_page_config(
    page_title="LeaseLogic - AI Lease Analysis",
    page_icon="📜",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Initialize session state
if "lease_uploaded" not in st.session_state:
    st.session_state.lease_uploaded = False
if "collection_name" not in st.session_state:
    st.session_state.collection_name = None
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []

# Title and description
st.title("📜 LeaseLogic")
st.markdown("""
AI-powered lease analysis using multi-agent reasoning and tenant protection law.

**How it works:**
1. Upload your lease PDF
2. Select your state
3. Ask questions about your lease
4. Get analysis comparing your lease terms vs. state law
""")

# Sidebar - Lease Upload
with st.sidebar:
    st.header("🏠 Your Lease")

    # Filter state selector to populated law vector stores
    candidate_states = ["california", "new_york", "texas", "florida"]
    try:
        available_states = get_vectorstore_manager().get_available_law_states(candidate_states)
    except Exception:
        logger.exception("Failed to inspect available law collections")
        available_states = []

    if not available_states:
        available_states = ["california"]

    unavailable_states = [s for s in candidate_states if s not in available_states]

    state_location = st.selectbox(
        "Select Your State",
        available_states,
        index=0,
        help="States with populated tenant law collections",
    )

    if unavailable_states:
        st.caption(
            "Unavailable states (law corpus not indexed): "
            + ", ".join(s.replace("_", " ").title() for s in unavailable_states)
        )

    # PDF Upload
    uploaded_file = st.file_uploader(
        "Upload Your Lease (PDF)",
        type=["pdf"],
        help="Upload your residential lease agreement",
    )

    if uploaded_file:
        if not st.session_state.lease_uploaded or st.session_state.collection_name is None:
            with st.spinner("[Lease] Processing your lease..."):
                temp_path = None
                try:
                    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_file:
                        tmp_file.write(uploaded_file.getvalue())
                        temp_path = tmp_file.name

                    processor = LeaseDocumentProcessor()
                    chunks = processor.process_lease_pdf(
                        temp_path,
                        lease_metadata={
                            "state": state_location,
                            "source_file": uploaded_file.name,
                        },
                    )
                    if not chunks:
                        raise ValueError("No text could be extracted from the uploaded PDF.")

                    st.success(f"[OK] Processed {len(chunks)} chunks")

                    collection_name = f"lease_{uuid.uuid4().hex[:16]}"
                    vsm = get_vectorstore_manager()
                    vsm.create_lease_vectorstore(chunks, collection_name)

                    st.session_state.lease_uploaded = True
                    st.session_state.collection_name = collection_name

                    st.success("[OK] Lease indexed!")
                    st.info(f"Collection: `{collection_name}`")

                except Exception:
                    logger.exception("Error processing uploaded lease PDF")
                    st.error(
                        "[ERROR] Unable to process the uploaded lease PDF. "
                        "Please verify the file is a valid PDF and try again."
                    )
                finally:
                    if temp_path and os.path.exists(temp_path):
                        try:
                            os.unlink(temp_path)
                        except OSError:
                            logger.warning("Failed to remove temporary file %s", temp_path)
        else:
            st.success(f"[OK] Lease loaded: `{st.session_state.collection_name}`")
            if st.button("Upload Different Lease"):
                old_collection = st.session_state.collection_name
                if old_collection:
                    try:
                        get_vectorstore_manager().delete_collection(old_collection)
                    except Exception:
                        logger.warning(
                            "Best-effort cleanup failed for collection %s",
                            old_collection,
                        )
                st.session_state.lease_uploaded = False
                st.session_state.collection_name = None
                st.session_state.chat_history = []
                st.rerun()

    st.markdown("---")
    st.caption("LeaseLogic v1.0 | Multi-Agent RAG System")

# Main area - Q&A Interface
if st.session_state.lease_uploaded:
    st.header("💬 Ask About Your Lease")

    # Display chat history
    for entry in st.session_state.chat_history:
        with st.chat_message("user"):
            st.write(entry["question"])
        with st.chat_message("assistant"):
            st.markdown(entry["answer"])

            with st.expander("[Analysis] Analysis Details"):
                if "query_scope" in entry["metadata"]:
                    scope_emoji = {
                        "lease_only": "[Lease]",
                        "law_only": "[Law Agent]",
                        "both": "[Both]",
                    }
                    st.info(
                        f"{scope_emoji.get(entry['metadata']['query_scope'], '[Both]')} "
                        f"**Scope:** {entry['metadata']['query_scope'].replace('_', ' ').title()}"
                    )
                    if "classification_reasoning" in entry["metadata"]:
                        st.caption(f"Reasoning: {entry['metadata']['classification_reasoning']}")
                    st.markdown("---")

                col1, col2, col3, col4 = st.columns(4)
                with col1:
                    st.metric("Confidence", entry["metadata"]["confidence"])
                with col2:
                    st.metric("Quality Grade", f"{entry['metadata']['quality_grade']}/10")
                with col3:
                    st.metric("Iterations", entry["metadata"]["iterations"])
                with col4:
                    if entry["metadata"].get("query_scope") in ["lease_only", "both", None]:
                        st.metric("Lease Similarity", f"{entry['metadata']['lease_score']:.2f}")
                    else:
                        st.metric("Lease Similarity", "N/A")

                if entry["metadata"].get("query_scope") in ["law_only", "both", None]:
                    st.caption(f"Law Similarity: {entry['metadata']['law_score']:.2f}")
                else:
                    st.caption("Law Similarity: N/A")

    # Question input
    user_question = st.chat_input("Ask a question about your lease...")

    if user_question:
        with st.chat_message("user"):
            st.write(user_question)

        with st.chat_message("assistant"):
            with st.spinner("🤔 Analyzing..."):
                try:
                    result = run_analysis(
                        user_query=user_question,
                        lease_collection_name=st.session_state.collection_name,
                        state_location=state_location,
                    )

                    st.markdown(result["final_answer"])

                    metadata = {
                        "confidence": result.get("confidence", "UNKNOWN"),
                        "quality_grade": result.get("retrieval_quality_grade") or 0,
                        "iterations": result.get("requery_count", 1) or 1,
                        "lease_score": result.get("lease_retrieval_score") or 0.0,
                        "law_score": result.get("law_retrieval_score") or 0.0,
                        "query_scope": result.get("query_scope", "both"),
                        "classification_reasoning": result.get("classification_reasoning", "N/A"),
                    }

                    with st.expander("[Analysis] Analysis Details"):
                        st.subheader("[Classifier] Query Classification")
                        scope_emoji = {
                            "lease_only": "[Lease]",
                            "law_only": "[Law Agent]",
                            "both": "[Both]",
                        }
                        st.info(
                            f"{scope_emoji.get(metadata['query_scope'], '[Both]')} "
                            f"**Scope:** {metadata['query_scope'].replace('_', ' ').title()}"
                        )
                        st.caption(f"Reasoning: {metadata['classification_reasoning']}")

                        st.markdown("---")

                        col1, col2, col3, col4 = st.columns(4)
                        with col1:
                            st.metric("Confidence", metadata["confidence"])
                        with col2:
                            st.metric("Quality Grade", f"{metadata['quality_grade']}/10")
                        with col3:
                            st.metric("Iterations", metadata["iterations"])
                        with col4:
                            if metadata["query_scope"] in ["lease_only", "both"]:
                                st.metric("Lease Similarity", f"{metadata['lease_score']:.2f}")
                            else:
                                st.metric("Lease Similarity", "N/A")

                        if metadata["query_scope"] in ["law_only", "both"]:
                            st.caption(f"Law Similarity: {metadata['law_score']:.2f}")
                        else:
                            st.caption("Law Similarity: N/A")

                        if st.checkbox("Show Detailed Findings"):
                            if metadata["query_scope"] in ["lease_only", "both"]:
                                st.subheader("[Lease] Lease Finding")
                                st.write(result.get("lease_finding", "N/A"))

                            if metadata["query_scope"] in ["law_only", "both"]:
                                st.subheader("[Law Agent] Law Finding")
                                st.write(result.get("law_finding", "N/A"))

                    st.session_state.chat_history.append({
                        "question": user_question,
                        "answer": result["final_answer"],
                        "metadata": metadata,
                    })

                except Exception:
                    logger.exception("Error analyzing lease question")
                    st.error("[ERROR] Unable to complete lease analysis. Please try again.")

else:
    st.info("👈 Upload your lease PDF in the sidebar to get started")

    st.subheader("Example Questions")
    st.markdown("""
    - Can my landlord charge a $300 late fee?
    - How much notice does my landlord need to give before entering?
    - What is the maximum security deposit allowed?
    - Can I break my lease early if I get a new job?
    - Is my landlord required to provide air conditioning?
    """)

    st.subheader("Features")
    col1, col2 = st.columns(2)
    with col1:
        st.markdown("""
        **[Classifier] Multi-Agent Analysis**
        - Lease document search
        - State law research
        - Quality verification
        - Answer synthesis
        """)
    with col2:
        st.markdown("""
        **[Law Agent] Legal Intelligence**
        - State tenant law database
        - Federal housing law coverage
        - Conflict detection
        - Plain-language explanations
        """)
