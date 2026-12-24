import logging
import os
import re
from typing import Dict, List, Optional, Tuple

from langchain_text_splitters import RecursiveCharacterTextSplitter
from PyPDF2 import PdfReader

logger = logging.getLogger(__name__)

try:
    from pdf2image import convert_from_path
    import pytesseract
    from PIL import Image

    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False
    logger.warning("OCR not available. Install: pip install pytesseract pdf2image Pillow")


class LeaseDocumentProcessor:
    """Processes lease PDF documents into structured chunks"""

    _PAGE_MARKER_RE = re.compile(r"^---\s*PAGE\s+\d+\s*---$")
    _RUNNING_HEADER_RE = re.compile(r"^Page\s+\d+\b")

    _FORM_A_HEADING_RE = re.compile(
        r"^\s*(?:(?:SECTION|ARTICLE)\s+)?\d+(?:(?:\.\d+)+[\.\)]?|[\.\)])\s+([^\n.:]{2,80})(?:[.:]|$)"
    )
    _FORM_B_COLON_HEADING_RE = re.compile(
        r"^\s*([A-Z][A-Za-z0-9\s/&,-]{2,60})\s*:\s*"
    )
    _FORM_B_CAPS_HEADING_RE = re.compile(
        r"^\s*([A-Z][A-Z0-9\s/&,-]{3,60})\s*$"
    )
    _BOILERPLATE_PREFIXES = (
        "THIS AGREEMENT",
        "THIS LEASE",
        "THIS RENTAL AGREEMENT",
        "IN WITNESS WHEREOF",
        "WHEREAS",
        "WITNESSETH",
        "NOW THEREFORE",
    )

    # Checked in order; late_fees MUST precede rent_payment.
    _SECTION_TITLE_PATTERNS: List[Tuple[str, re.Pattern]] = [
        ("late_fees", re.compile(r"\b(?:late\s+fees?|late\s+charges?|late\s+payments?|delinquent\s+rent|returned\s+checks?)\b", re.IGNORECASE)),
        ("security_deposit", re.compile(r"\b(?:security\s+deposits?|damage\s+deposits?|deposits?)\b", re.IGNORECASE)),
        ("rent_payment", re.compile(r"\b(?:rents?|monthly\s+rent|rental\s+payments?|payment\s+of\s+rent|base\s+rent)\b", re.IGNORECASE)),
        ("maintenance", re.compile(r"\b(?:maintenance|repairs?|upkeep|habitability)\b", re.IGNORECASE)),
        ("termination", re.compile(r"\b(?:terminations?|early\s+termination|breaking\s+(?:the\s+)?lease|end(?:ing)?\s+(?:of\s+)?(?:lease|tenancy)|cancellation|surrender)\b", re.IGNORECASE)),
        ("utilities", re.compile(r"\b(?:utilit(?:y|ies)|electric(?:ity)?|water|gas|trash|sewer)\b", re.IGNORECASE)),
        ("pets", re.compile(r"\b(?:pets?|animals?)\b", re.IGNORECASE)),
        ("entry_notice", re.compile(r"\b(?:entry|access|landlord\s+entry|right\s+of\s+entry|notice\s+of\s+entry|inspection)\b", re.IGNORECASE)),
        ("renewal", re.compile(r"\b(?:renewals?|extensions?|holdover|month-to-month)\b", re.IGNORECASE)),
    ]

    def __init__(self, chunk_size: int = 1000, chunk_overlap: int = 200):
        """
        Initialize processor.

        Args:
            chunk_size: Target size for each chunk (in characters)
            chunk_overlap: Overlap between chunks to preserve context
        """
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

        # LangChain's recursive splitter tries to keep semantic units together
        self.text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            separators=["\n\n", "\n", ". ", " ", ""],
        )

    def extract_text_from_pdf(self, pdf_path: str, use_ocr: Optional[bool] = None) -> str:
        """
        Extract text from PDF with automatic OCR fallback.

        Args:
            pdf_path: Path to PDF file
            use_ocr: Force OCR usage (None = auto-detect, False = disable OCR)

        Returns:
            Extracted text as string
        """
        reader = PdfReader(pdf_path)
        num_pages = len(reader.pages)
        if num_pages == 0:
            raise ValueError(f"PDF '{pdf_path}' contains 0 pages.")

        text = ""
        content_chars = 0

        for page_num, page in enumerate(reader.pages):
            page_text = page.extract_text() or ""
            content_chars += len(page_text.strip())
            text += f"\n--- PAGE {page_num + 1} ---\n"
            text += page_text + "\n"

        text_density = content_chars / num_pages
        should_use_ocr = (use_ocr is True) or (use_ocr is None and text_density < 50)

        if should_use_ocr:
            if not OCR_AVAILABLE:
                raise ImportError(
                    "PDF appears to be scanned but OCR not available. "
                    "Install: pip install pytesseract pdf2image Pillow && brew install tesseract"
                )
            text = self._extract_text_with_ocr(pdf_path, total_pages=num_pages)

        return text

    def _extract_text_with_ocr(
        self,
        pdf_path: str,
        total_pages: Optional[int] = None,
        dpi: int = 200,
        max_pages: int = 50,
    ) -> str:
        """
        Extract text using OCR (for scanned PDFs), one page at a time.

        Args:
            pdf_path: Path to PDF file
            total_pages: Precomputed page count if available
            dpi: DPI for PDF rasterization
            max_pages: Maximum number of pages to OCR

        Returns:
            OCR-extracted text
        """
        page_count = total_pages if total_pages is not None else len(PdfReader(pdf_path).pages)
        if page_count == 0:
            raise ValueError(f"PDF '{pdf_path}' contains 0 pages.")

        pages_to_process = min(page_count, max_pages)
        if page_count > max_pages:
            logger.warning(
                "PDF '%s' has %d pages; capping OCR at %d pages.",
                pdf_path,
                page_count,
                max_pages,
            )

        text = ""
        for page_num in range(1, pages_to_process + 1):
            images = convert_from_path(
                pdf_path,
                dpi=dpi,
                first_page=page_num,
                last_page=page_num,
            )
            for image in images:
                preprocessed = None
                try:
                    preprocessed = self._preprocess_image_for_ocr(image)
                    page_text = pytesseract.image_to_string(preprocessed) or ""
                    text += f"\n--- PAGE {page_num} ---\n"
                    text += page_text + "\n"
                finally:
                    if preprocessed is not None and preprocessed is not image and hasattr(preprocessed, "close"):
                        preprocessed.close()
                    if image is not None and hasattr(image, "close"):
                        image.close()

        return text

    def _preprocess_image_for_ocr(self, image):
        """Improve OCR accuracy with image preprocessing."""
        from PIL import ImageEnhance, ImageFilter

        grayscale = image.convert("L")
        try:
            enhancer = ImageEnhance.Contrast(grayscale)
            contrasted = enhancer.enhance(2)
        finally:
            if grayscale is not image and hasattr(grayscale, "close"):
                grayscale.close()

        try:
            sharpened = contrasted.filter(ImageFilter.SHARPEN)
        finally:
            if contrasted is not image and hasattr(contrasted, "close"):
                contrasted.close()

        return sharpened

    @classmethod
    def _classify_heading_title(cls, title: str) -> str:
        """Classify an extracted heading title into a canonical section label."""
        for label, pattern in cls._SECTION_TITLE_PATTERNS:
            if pattern.search(title):
                return label
        return "general"

    @classmethod
    def _extract_heading_title(cls, line_no_eol: str) -> Optional[str]:
        """Extract a heading title from a single line, or None if not a heading."""
        match_a = cls._FORM_A_HEADING_RE.match(line_no_eol)
        if match_a:
            return match_a.group(1).strip()

        stripped_upper = line_no_eol.lstrip().upper()
        if any(stripped_upper.startswith(prefix) for prefix in cls._BOILERPLATE_PREFIXES):
            return None

        match_b_colon = cls._FORM_B_COLON_HEADING_RE.match(line_no_eol)
        if match_b_colon:
            return match_b_colon.group(1).strip()

        match_b_caps = cls._FORM_B_CAPS_HEADING_RE.match(line_no_eol)
        if match_b_caps:
            return match_b_caps.group(1).strip()

        return None

    def _partition_into_sections(self, text: str) -> List[Tuple[str, str]]:
        """
        Partition document text losslessly into contiguous (label, span_text) spans.

        Guarantees "".join(span for _, span in partitions) == text.
        """
        if not text or not text.strip():
            return []

        headings: List[Tuple[int, str]] = []
        offset = 0

        for line in text.splitlines(keepends=True):
            line_no_eol = line.rstrip("\r\n")
            stripped = line_no_eol.strip()

            if (
                stripped
                and not self._PAGE_MARKER_RE.match(stripped)
                and not self._RUNNING_HEADER_RE.match(stripped)
            ):
                title = self._extract_heading_title(line_no_eol)
                if title:
                    label = self._classify_heading_title(title)
                    headings.append((offset, label))

            offset += len(line)

        has_canonical = any(label not in {"preamble", "general"} for _, label in headings)
        if not has_canonical:
            return [("full_document", text)]

        raw_spans: List[Tuple[str, str]] = []
        if headings[0][0] > 0:
            raw_spans.append(("preamble", text[0 : headings[0][0]]))

        for idx, (start, label) in enumerate(headings):
            end = headings[idx + 1][0] if idx + 1 < len(headings) else len(text)
            if end > start:
                raw_spans.append((label, text[start:end]))

        coalesced: List[Tuple[str, str]] = []
        for label, span_text in raw_spans:
            if not span_text:
                continue
            if coalesced and coalesced[-1][0] == label:
                prev_label, prev_text = coalesced[-1]
                coalesced[-1] = (prev_label, prev_text + span_text)
            else:
                coalesced.append((label, span_text))

        return coalesced

    def detect_sections(self, text: str) -> Dict[str, str]:
        """
        Detect lease sections and group partitioned spans by label in encounter order.

        Returns:
            Dict mapping section names to their text content
        """
        partitions = self._partition_into_sections(text)
        sections: Dict[str, str] = {}

        for label, span_text in partitions:
            if label in sections:
                sections[label] = f"{sections[label]}\n\n{span_text}"
            else:
                sections[label] = span_text

        return sections

    def chunk_document(self, text: str, metadata: Dict = None) -> List[Dict]:
        """
        Split document into chunks with section metadata.

        Iterates contiguous partitions directly so chunk order matches document order,
        then assigns accurate per-section totals in a second pass.
        """
        chunks: List[Dict] = []
        section_counts: Dict[str, int] = {}

        for section_name, span_text in self._partition_into_sections(text):
            section_chunks = self.text_splitter.split_text(span_text)
            for chunk_text in section_chunks:
                chunk_idx = section_counts.get(section_name, 0)
                section_counts[section_name] = chunk_idx + 1

                chunk_metadata = metadata.copy() if metadata else {}
                chunk_metadata.update({
                    "section": section_name,
                    "chunk_index": chunk_idx,
                })
                chunks.append({
                    "text": chunk_text,
                    "metadata": chunk_metadata,
                })

        for chunk in chunks:
            sec = chunk["metadata"]["section"]
            chunk["metadata"]["section_total_chunks"] = section_counts[sec]

        return chunks

    def process_lease_pdf(
        self,
        pdf_path: str,
        lease_metadata: Dict = None,
        use_ocr: Optional[bool] = None,
    ) -> List[Dict]:
        """
        Complete processing pipeline for a lease PDF.

        Args:
            pdf_path: Path to lease PDF
            lease_metadata: Optional metadata (state, lease_type, etc.)
            use_ocr: Force/disable OCR (None = auto-detect)

        Returns:
            List of chunks ready for embedding
        """
        text = self.extract_text_from_pdf(pdf_path, use_ocr=use_ocr)

        base_metadata = dict(lease_metadata) if lease_metadata else {}
        base_metadata.setdefault("source_file", pdf_path)
        base_metadata["total_pages"] = text.count("--- PAGE")

        chunks = self.chunk_document(text, base_metadata)

        logger.info(
            "Processed %s: %d chars, %d sections, %d chunks",
            pdf_path,
            len(text),
            len(set(c["metadata"]["section"] for c in chunks)),
            len(chunks),
        )

        return chunks


if __name__ == "__main__":
    processor = LeaseDocumentProcessor()
    sample_pdf = "data/leases/sample_lease.pdf"

    if os.path.exists(sample_pdf):
        chunks = processor.process_lease_pdf(
            sample_pdf,
            lease_metadata={"state": "california", "lease_type": "residential"},
        )
        print(f"\nFirst chunk preview:")
        print(f"Section: {chunks[0]['metadata']['section']}")
        print(f"Text: {chunks[0]['text'][:200]}...")
    else:
        print(f"Please add a sample PDF to {sample_pdf} for testing")
