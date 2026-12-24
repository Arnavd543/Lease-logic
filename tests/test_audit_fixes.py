import inspect
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage
from langchain_core.runnables import Runnable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents import classifier_agent, law_agent, lease_agent, supervisor, synthesis_agent, verifier_agent
from src.chains.corrective_rag import CorrectiveRAG, RetrievalGrader
from src.chains.rag_chain import LawRAG, LeaseRAG
from src.tools import pdf_processor
from src.tools.embeddings import VectorStoreManager, distance_to_similarity, validate_collection_name
from src.tools.pdf_processor import LeaseDocumentProcessor
from src.utils.clients import clear_client_caches, get_llm, get_vectorstore_manager


class FakeDeterministicEmbeddings(Embeddings):
    """Deterministic offline embeddings based on character/keyword hashing."""

    def __init__(self, dim: int = 16):
        self.dim = dim

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for idx, ch in enumerate(text.lower().encode("utf-8")):
            vec[(ch + idx) % self.dim] += 1.0
        norm = sum(v * v for v in vec) ** 0.5
        if norm > 0:
            vec = [v / norm for v in vec]
        else:
            vec[0] = 1.0
        return vec

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class FakeChatModel(Runnable):
    """Minimal Runnable-compatible fake chat model returning deterministic AIMessages."""

    def __init__(self, responder):
        self._responder = responder
        self.calls = []

    def invoke(self, input, config=None, **kwargs):
        self.calls.append(input)
        content = self._responder(input, len(self.calls))
        return AIMessage(content=content)


class TestB1AndB9PDFProcessor(unittest.TestCase):
    def setUp(self):
        self.processor = LeaseDocumentProcessor(chunk_size=150, chunk_overlap=20)

    def test_os_imported_at_top_level(self):
        self.assertTrue(hasattr(pdf_processor, "os"))

    def test_zero_page_pdf_raises_value_error(self):
        fake_reader = SimpleNamespace(pages=[])
        with patch.object(pdf_processor, "PdfReader", return_value=fake_reader):
            with self.assertRaises(ValueError):
                self.processor.extract_text_from_pdf("empty.pdf")

    def test_density_ignores_page_markers_and_respects_use_ocr_false(self):
        # 10 pages with only 10 content chars each -> markers alone would be ~180 chars,
        # but content density is 10 < 50.
        pages = [SimpleNamespace(extract_text=lambda: "1234567890") for _ in range(10)]
        fake_reader = SimpleNamespace(pages=pages)

        with patch.object(pdf_processor, "PdfReader", return_value=fake_reader):
            with patch.object(pdf_processor, "OCR_AVAILABLE", True):
                with patch.object(
                    self.processor,
                    "_extract_text_with_ocr",
                    return_value="\n--- PAGE 1 ---\nOCR TEXT\n",
                ) as mock_ocr:
                    out_auto = self.processor.extract_text_from_pdf("scan.pdf", use_ocr=None)
                    self.assertIn("OCR TEXT", out_auto)
                    mock_ocr.assert_called_once_with("scan.pdf", total_pages=10)

                    mock_ocr.reset_mock()
                    out_no_ocr = self.processor.extract_text_from_pdf("scan.pdf", use_ocr=False)
                    mock_ocr.assert_not_called()
                    self.assertIn("1234567890", out_no_ocr)

    def test_use_ocr_true_without_ocr_available_raises_import_error(self):
        pages = [SimpleNamespace(extract_text=lambda: "x" * 100)]
        fake_reader = SimpleNamespace(pages=pages)
        with patch.object(pdf_processor, "PdfReader", return_value=fake_reader):
            with patch.object(pdf_processor, "OCR_AVAILABLE", False):
                with self.assertRaises(ImportError):
                    self.processor.extract_text_from_pdf("lease.pdf", use_ocr=True)

    def test_ocr_caps_pages_and_closes_images_in_finally(self):
        class FakeImg:
            def __init__(self, name):
                self.name = name
                self.closed = False

            def close(self):
                self.closed = True

        originals = []
        preprocessed_imgs = []

        def fake_convert(pdf_path, dpi, first_page, last_page):
            img = FakeImg(f"orig_{first_page}")
            originals.append(img)
            return [img]

        def fake_preprocess(img):
            prep = FakeImg(f"prep_{img.name}")
            preprocessed_imgs.append(prep)
            return prep

        fake_pytesseract = SimpleNamespace(image_to_string=lambda im: f"text from {im.name}")

        with patch.object(pdf_processor, "convert_from_path", side_effect=fake_convert, create=True) as mock_conv:
            with patch.object(pdf_processor, "pytesseract", fake_pytesseract, create=True):
                with patch.object(self.processor, "_preprocess_image_for_ocr", side_effect=fake_preprocess):
                    with self.assertLogs(pdf_processor.logger, level=logging.WARNING):
                        result = self.processor._extract_text_with_ocr(
                            "long.pdf", total_pages=5, dpi=200, max_pages=3
                        )

        self.assertEqual(mock_conv.call_count, 3)
        self.assertIn("--- PAGE 3 ---", result)
        self.assertTrue(all(im.closed for im in originals))
        self.assertTrue(all(im.closed for im in preprocessed_imgs))

        # Also verify closure when pytesseract raises
        originals.clear()
        preprocessed_imgs.clear()
        failing_pytesseract = SimpleNamespace(
            image_to_string=MagicMock(side_effect=RuntimeError("tesseract crash"))
        )
        with patch.object(pdf_processor, "convert_from_path", side_effect=fake_convert, create=True):
            with patch.object(pdf_processor, "pytesseract", failing_pytesseract, create=True):
                with patch.object(self.processor, "_preprocess_image_for_ocr", side_effect=fake_preprocess):
                    with self.assertRaises(RuntimeError):
                        self.processor._extract_text_with_ocr("fail.pdf", total_pages=2, max_pages=2)
        self.assertTrue(all(im.closed for im in originals))
        self.assertTrue(all(im.closed for im in preprocessed_imgs))

    def test_partition_lossless_and_heading_classification(self):
        sample_text = (
            "THIS AGREEMENT is made on Jan 1, 2026 between Landlord and Tenant.\n"
            "--- PAGE 1 ---\n"
            "Page 1 of 3\n"
            "1. MONTHLY RENT.\n"
            "Tenant shall pay $2,500 per month. Late fees are described below.\n"
            "2. LATE PAYMENT CHARGES:\n"
            "A $50 late fee applies after 5 days. Rent is still due on the 1st.\n"
            "--- PAGE 2 ---\n"
            "SECURITY DEPOSIT\n"
            "Tenant deposits $2,500 as security deposit.\n"
            "3.1 Utilities and Trash.\n"
            "Tenant pays electricity and water. Landlord pays trash.\n"
            "PETS:\n"
            "No pets allowed without written consent.\n"
        )

        partitions = self.processor._partition_into_sections(sample_text)
        self.assertEqual("".join(span for _, span in partitions), sample_text)

        labels = [label for label, _ in partitions]
        self.assertEqual(
            labels,
            ["preamble", "rent_payment", "late_fees", "security_deposit", "utilities", "pets"],
        )

        sections = self.processor.detect_sections(sample_text)
        self.assertEqual(list(sections.keys()), labels)

        # Empty/whitespace -> [] / {}
        self.assertEqual(self.processor._partition_into_sections("   \n\t "), [])
        self.assertEqual(self.processor.detect_sections(""), {})

        # Unstructured text without canonical headings -> full_document
        plain = "Line one of unstructured contract.\nLine two with no headings.\n"
        self.assertEqual(self.processor._partition_into_sections(plain), [("full_document", plain)])

    def test_chunk_document_preserves_order_and_per_section_counts(self):
        doc = (
            "1. RENT:\n" + ("Rent clause sentence. " * 20) + "\n"
            "2. PETS:\n" + ("Pets clause sentence. " * 4) + "\n"
            "3. RENTAL PAYMENT:\n" + ("Additional rent clause. " * 15) + "\n"
        )
        chunks = self.processor.chunk_document(doc, metadata={"state": "california"})
        rent_chunks = [c for c in chunks if c["metadata"]["section"] == "rent_payment"]
        self.assertGreater(len(rent_chunks), 2)
        self.assertEqual(
            [c["metadata"]["chunk_index"] for c in rent_chunks],
            list(range(len(rent_chunks))),
        )
        self.assertTrue(
            all(c["metadata"]["section_total_chunks"] == len(rent_chunks) for c in rent_chunks)
        )

    def test_process_lease_pdf_does_not_mutate_metadata(self):
        caller_meta = {"state": "california", "source_file": "my_lease.pdf"}
        with patch.object(
            self.processor,
            "extract_text_from_pdf",
            return_value="\n--- PAGE 1 ---\n1. RENT:\nMonthly rent is $2000.\n",
        ):
            chunks = self.processor.process_lease_pdf("/tmp/fake.pdf", lease_metadata=caller_meta)

        self.assertEqual(caller_meta, {"state": "california", "source_file": "my_lease.pdf"})
        self.assertEqual(chunks[0]["metadata"]["source_file"], "my_lease.pdf")
        self.assertEqual(chunks[0]["metadata"]["total_pages"], 1)


class TestB2B7B8B10VectorStore(unittest.TestCase):
    def test_validate_collection_name(self):
        self.assertEqual(validate_collection_name("lease_abc123"), "lease_abc123")
        for bad in ["ab", "a" * 64, "bad..name", "bad name", "-badstart", "badend-", "127.0.0.1"]:
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                validate_collection_name(bad)

    def test_distance_to_similarity(self):
        self.assertAlmostEqual(distance_to_similarity(0.0, "l2"), 1.0)
        self.assertAlmostEqual(distance_to_similarity(1.0, "l2"), 0.5)
        self.assertAlmostEqual(distance_to_similarity(3.0, "l2"), 0.0)
        self.assertAlmostEqual(distance_to_similarity(0.2, "cosine"), 0.8)
        self.assertAlmostEqual(distance_to_similarity(-0.5, "ip"), 1.0)

    def test_lazy_embeddings_without_openai_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("OPENAI_API_KEY", None)
                vsm = VectorStoreManager(persist_directory=tmpdir)
                self.assertIsNone(vsm._embeddings)

    def test_vectorstore_crud_and_state_filtering(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_emb = FakeDeterministicEmbeddings()
            vsm = VectorStoreManager(persist_directory=tmpdir, embeddings=fake_emb)

            with self.assertRaises(ValueError):
                vsm.create_lease_vectorstore([], "empty_chunks_col")

            with self.assertRaises(ValueError):
                vsm.load_vectorstore("missing_collection")
            self.assertFalse(vsm.collection_exists("missing_collection"))

            chunks_v1 = [
                {"text": "Monthly rent is $2500 due on the 1st.", "metadata": {"section": "rent_payment"}},
                {"text": "Late fee is $300 after 5 days.", "metadata": {"section": "late_fees"}},
            ]
            vsm.create_lease_vectorstore(chunks_v1, "lease_test_1")
            self.assertTrue(vsm.collection_exists("lease_test_1", require_non_empty=True))

            # Re-index same collection: count should not duplicate
            chunks_v2 = [
                {"text": "Monthly rent is $2800 due on the 1st.", "metadata": {"section": "rent_payment"}},
            ]
            vsm.create_lease_vectorstore(chunks_v2, "lease_test_1")
            col = vsm.chroma_client.get_collection("lease_test_1")
            self.assertEqual(col.count(), 1)

            results = vsm.search_lease("monthly rent", collection_name="lease_test_1", k=1)
            self.assertEqual(len(results), 1)
            self.assertIn("score", results[0])
            self.assertIn("distance", results[0])
            self.assertGreaterEqual(results[0]["score"], 0.0)
            self.assertLessEqual(results[0]["score"], 1.0)

            # Empty collection rejected by load_vectorstore and get_available_law_states
            vsm.chroma_client.create_collection("florida_laws")
            self.assertTrue(vsm.collection_exists("florida_laws", require_non_empty=False))
            self.assertFalse(vsm.collection_exists("florida_laws", require_non_empty=True))
            with self.assertRaises(ValueError):
                vsm.load_vectorstore("florida_laws")

            vsm.create_lease_vectorstore(
                [{"text": "CA Civil Code 1950.5 security deposit", "metadata": {"section": "1950.5"}}],
                "california_laws",
            )
            available = vsm.get_available_law_states(["california", "new_york", "texas", "florida"])
            self.assertEqual(available, ["california"])

            self.assertTrue(vsm.delete_collection("lease_test_1"))
            self.assertFalse(vsm.delete_collection("lease_test_1"))


class TestB3DockerHardening(unittest.TestCase):
    def test_dockerignore_patterns(self):
        content = (PROJECT_ROOT / ".dockerignore").read_text()
        for expected in [
            "data/vector_stores/",
            "data/leases/",
            "*.pdf",
            "*.sqlite3",
            ".env",
            ".env.*",
            "!.env.example",
            "venv/",
            "tests/",
            "docs/",
            "notebooks/",
            "*.md",
            "temp_lease.pdf",
        ]:
            self.assertIn(expected, content)

    def test_dockerfile_hardened(self):
        content = (PROJECT_ROOT / "Dockerfile").read_text()
        self.assertIn("--no-install-recommends", content)
        self.assertIn("tesseract-ocr", content)
        self.assertIn("poppler-utils", content)
        self.assertIn("COPY app.py ./", content)
        self.assertIn("COPY config/ ./config/", content)
        self.assertIn("COPY src/ ./src/", content)
        self.assertNotIn("COPY . .", content)
        self.assertIn("appuser", content)
        self.assertIn("USER appuser", content)
        self.assertIn("/app/data/vector_stores", content)
        self.assertIn("/app/data/laws", content)


class TestB4B5B6AgentsAndChains(unittest.TestCase):
    def setUp(self):
        clear_client_caches()

    def tearDown(self):
        clear_client_caches()

    def test_clients_caching_and_clear(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-offline"}):
                vsm1 = get_vectorstore_manager(tmpdir)
                vsm2 = get_vectorstore_manager(tmpdir)
                self.assertIs(vsm1, vsm2)

                llm1 = get_llm("gpt-4o-mini", temperature=0.0)
                llm2 = get_llm("gpt-4o-mini", temperature=0.0)
                self.assertIs(llm1, llm2)

                clear_client_caches()
                vsm3 = get_vectorstore_manager(tmpdir)
                self.assertIsNot(vsm1, vsm3)

    def test_rag_empty_docs_guard_skips_llm(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            vsm = VectorStoreManager(persist_directory=tmpdir, embeddings=FakeDeterministicEmbeddings())
            fake_llm = MagicMock()

            lease_rag = LeaseRAG("some_col", vsm=vsm, llm=fake_llm)
            msg = lease_rag.analyze("What is the rent?", [])
            self.assertIn("No relevant", msg)
            fake_llm.invoke.assert_not_called()

            law_rag = LawRAG("california", vsm=vsm, llm=fake_llm)
            law_msg = law_rag.analyze("What is the cap?", [])
            self.assertIn("No relevant", law_msg)
            fake_llm.invoke.assert_not_called()

    def test_corrective_rag_formatting_skip_grading_and_zero_grade(self):
        grader = RetrievalGrader(llm=FakeChatModel(lambda *_: '{"grade": 0, "reasoning": "Bad", "needs_requery": true}'))
        formatted = grader._format_docs_for_grading([
            {"text": "Clause A", "metadata": {"section": "rent_payment"}, "score": 0.876},
            {"text": "Clause B", "metadata": {}, "score": None},
        ])
        self.assertIn("Similarity score (0-1, higher is better): 0.88", formatted)
        self.assertIn("Similarity score (0-1, higher is better): N/A", formatted)

        fake_base = MagicMock()
        fake_base.run.return_value = {
            "retrieved_docs": [{"text": "x", "metadata": {}, "score": 0.5}],
            "analysis": "Summary",
            "retrieval_score": 0.5,
        }

        # skip_grading=True must not instantiate grader/refiner
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPENAI_API_KEY", None)
            crag_skip = CorrectiveRAG(fake_base, max_iterations=0, skip_grading=True)
            self.assertEqual(crag_skip.max_iterations, 1)
            self.assertIsNone(crag_skip._grader)
            self.assertIsNone(crag_skip._refiner)
            skip_res = crag_skip.run("rent")
            self.assertEqual(skip_res["analysis"], "Summary")
            self.assertEqual(fake_base.run.call_count, 1)

        # Zero grade must still return a valid dict (never None)
        fake_refiner = SimpleNamespace(refine=lambda q, issue, it: f"{q} refined {it}")
        crag = CorrectiveRAG(fake_base, max_iterations=2, grader=grader, refiner=fake_refiner)
        res = crag.run("rent")
        self.assertIsNotNone(res)
        self.assertEqual(res["quality_grade"], 0)
        self.assertEqual(res["iterations"], 1)
        self.assertEqual(fake_base.run.call_count, 3)

    def test_supervisor_routing_and_best_snapshot_restoration(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            vsm = VectorStoreManager(persist_directory=tmpdir, embeddings=FakeDeterministicEmbeddings())
            vsm.create_lease_vectorstore(
                [{"text": "Late fee is $300 after 5 days.", "metadata": {"section": "late_fees"}}],
                "lease_123",
            )
            vsm.create_lease_vectorstore(
                [{"text": "California Civil Code 1671 limits liquidated damages / late fees.", "metadata": {"section": "1671", "title": "Late Fees", "jurisdiction": "state"}}],
                "california_laws",
            )

            # Graph caching vs uncached build_graph
            self.assertIsNot(supervisor.build_graph(), supervisor.build_graph())
            supervisor.get_compiled_graph.cache_clear()
            self.assertIs(supervisor.get_compiled_graph(), supervisor.get_compiled_graph())

            # Test should_requery routing labels
            self.assertEqual(
                supervisor.should_requery({"requery_count": 1, "needs_requery": True, "query_scope": "law_only"}),
                "requery_law",
            )
            self.assertEqual(
                supervisor.should_requery({"requery_count": 1, "needs_requery": True, "query_scope": "both"}),
                "requery_lease",
            )
            self.assertEqual(
                supervisor.should_requery({"requery_count": 3, "needs_requery": True, "query_scope": "law_only"}),
                "synthesize",
            )

            # End-to-end offline graph run where iter 1 gets grade 6, iter 2 gets 4, iter 3 gets 5.
            # Verifier must restore iter 1's snapshot (grade 6) for synthesis and final state.
            classifier_llm = FakeChatModel(
                lambda *_: '{"category": "both", "reasoning": "Needs lease and law"}'
            )
            lease_call_idx = {"n": 0}
            law_call_idx = {"n": 0}
            grader_grades = [6, 4, 5]
            grader_idx = {"n": 0}
            synthesizer_seen = {}

            def lease_resp(*_):
                lease_call_idx["n"] += 1
                return f"Lease finding iteration {lease_call_idx['n']}"

            def law_resp(*_):
                law_call_idx["n"] += 1
                return f"Law finding iteration {law_call_idx['n']}"

            def grade_resp(*_):
                g = grader_grades[grader_idx["n"]]
                grader_idx["n"] += 1
                return f'{{"grade": {g}, "reasoning": "Grade {g}", "needs_requery": {str(g < 7).lower()}}}'

            def synth_resp(prompt_val, _):
                synthesizer_seen["prompt"] = str(prompt_val)
                return "Final synthesized answer."

            def fake_get_llm(model, temperature=0.0):
                if model == "gpt-4o":
                    return FakeChatModel(synth_resp)
                # Differentiate based on stack / prompt or temperature
                if temperature == 0.3:
                    return FakeChatModel(lambda *_: "refined query")
                return FakeChatModel(lambda *_: "")

            # Patch each module's specific collaborators cleanly
            with patch("src.agents.classifier_agent.get_llm", return_value=classifier_llm), \
                 patch("src.chains.rag_chain.get_vectorstore_manager", return_value=vsm), \
                 patch("src.agents.lease_agent.QueryRefiner") as mock_lease_refiner, \
                 patch("src.agents.law_agent.QueryRefiner") as mock_law_refiner, \
                 patch("src.agents.synthesis_agent.get_llm", return_value=FakeChatModel(synth_resp)), \
                 patch("src.chains.corrective_rag.get_llm", return_value=FakeChatModel(grade_resp)), \
                 patch.object(LeaseRAG, "analyze", side_effect=lambda q, docs: lease_resp()), \
                 patch.object(LawRAG, "analyze", side_effect=lambda q, docs: law_resp()):

                mock_lease_refiner.return_value.refine.side_effect = lambda query, iteration, failure_reason="": f"{query} iter{iteration}"
                mock_law_refiner.return_value.refine.side_effect = lambda query, iteration, failure_reason="": f"{query} law_iter{iteration}"

                supervisor.get_compiled_graph.cache_clear()
                final_state = supervisor.run_analysis(
                    user_query="Is my $300 late fee legal?",
                    lease_collection_name="lease_123",
                    state_location="california",
                )

            # For "both", law_agent must NOT call QueryRefiner (reuses lease_agent's refined query)
            self.assertEqual(mock_lease_refiner.return_value.refine.call_count, 2)
            self.assertEqual(mock_law_refiner.return_value.refine.call_count, 0)

            self.assertEqual(final_state["requery_count"], 3)
            self.assertEqual(final_state["retrieval_quality_grade"], 6)
            self.assertEqual(final_state["lease_finding"], "Lease finding iteration 1")
            self.assertEqual(final_state["law_finding"], "Law finding iteration 1")
            self.assertEqual(final_state["confidence"], "MEDIUM")
            self.assertIn("Lease finding iteration 1", synthesizer_seen["prompt"])
            self.assertIn("Law finding iteration 1", synthesizer_seen["prompt"])

    def test_law_only_requery_routes_to_law_agent_and_refines_once(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            vsm = VectorStoreManager(persist_directory=tmpdir, embeddings=FakeDeterministicEmbeddings())
            vsm.create_lease_vectorstore(
                [{"text": "CA Civil Code 1950.5 security deposit", "metadata": {"section": "1950.5", "title": "Deposit", "jurisdiction": "state"}}],
                "california_laws",
            )

            grader_grades = [4, 8]
            grader_idx = {"n": 0}

            def grade_resp(*_):
                g = grader_grades[grader_idx["n"]]
                grader_idx["n"] += 1
                return f'{{"grade": {g}, "reasoning": "Grade {g}", "needs_requery": {str(g < 7).lower()}}}'

            with patch("src.agents.classifier_agent.get_llm", return_value=FakeChatModel(lambda *_: '{"category": "law_only", "reasoning": "Law only"}')), \
                 patch("src.chains.rag_chain.get_vectorstore_manager", return_value=vsm), \
                 patch("src.agents.law_agent.QueryRefiner") as mock_law_refiner, \
                 patch("src.agents.synthesis_agent.get_llm", return_value=FakeChatModel(lambda *_: "Law answer")), \
                 patch("src.chains.corrective_rag.get_llm", return_value=FakeChatModel(grade_resp)), \
                 patch.object(LawRAG, "analyze", return_value="Law analysis") as mock_law_analyze, \
                 patch.object(LeaseRAG, "analyze") as mock_lease_analyze:

                mock_law_refiner.return_value.refine.return_value = "refined law query"
                supervisor.get_compiled_graph.cache_clear()
                final_state = supervisor.run_analysis(
                    user_query="What is CA max deposit?",
                    lease_collection_name="unused",
                    state_location="california",
                )

            mock_lease_analyze.assert_not_called()
            self.assertEqual(mock_law_analyze.call_count, 2)
            mock_law_refiner.return_value.refine.assert_called_once()
            self.assertEqual(final_state["retrieval_quality_grade"], 8)
            self.assertEqual(final_state["confidence"], "HIGH")

    def test_app_py_audit_invariants(self):
        app_src = (PROJECT_ROOT / "app.py").read_text()
        self.assertNotIn("temp_lease.pdf", app_src)
        self.assertNotIn("st.exception", app_src)
        self.assertIn("NamedTemporaryFile", app_src)
        self.assertIn("uuid.uuid4()", app_src)
        self.assertIn("get_available_law_states", app_src)
        self.assertIn("Lease Similarity", app_src)
        self.assertIn("Law Similarity", app_src)
        self.assertIn("delete_collection", app_src)


if __name__ == "__main__":
    unittest.main()
