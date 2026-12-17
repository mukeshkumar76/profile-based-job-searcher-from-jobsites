"""Resume file parsing utilities for PDF and DOCX uploads."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import List

logger = logging.getLogger(__name__)


class FileParseError(RuntimeError):
    """Raised when a resume file cannot be parsed into text."""


def _extract_pdf(data: bytes) -> str:
    """Extract text from a PDF byte string using pdfplumber."""
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover
        raise FileParseError(
            "pdfplumber is not installed. Run: pip install pdfplumber"
        ) from exc

    text_parts = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            try:
                page_text = page.extract_text() or ""
            except Exception as exc:  # pragma: no cover - per-page resilience
                logger.warning("Skipping unreadable PDF page: %s", exc)
                page_text = ""
            if page_text:
                text_parts.append(page_text)
    return "\n".join(text_parts).strip()


def _extract_docx(data: bytes) -> str:
    """Extract text from a DOCX byte string using python-docx."""
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover
        raise FileParseError(
            "python-docx is not installed. Run: pip install python-docx"
        ) from exc

    document = Document(io.BytesIO(data))
    lines: List[str] = []

    def read(container) -> None:
        """Paragraphs and table cells in reading order (many resumes use tables)."""
        for block in container.iter_inner_content():
            if hasattr(block, "rows"):
                seen = set()  # a merged cell is reported once per column it spans
                for row in block.rows:
                    for cell in row.cells:
                        if cell._tc not in seen:
                            seen.add(cell._tc)
                            read(cell)
            elif block.text.strip():
                properties = block._p.pPr
                is_bullet = (block.style.name or "").startswith("List") or (
                    properties is not None and properties.numPr is not None
                )
                text = block.text.strip()
                lines.append(f"\u2022 {text}" if is_bullet and text[0].isalnum() else text)

    # Names and contact details are often in the page header.
    if document.sections:
        read(document.sections[0].header)
    read(document)
    # The blank line marks a paragraph's end, so it is never taken for a line
    # that a PDF broke in two.
    return "\n\n".join(lines).strip()


def extract_text_from_bytes(data: bytes, filename: str) -> str:
    """Dispatch to the correct parser based on file extension."""
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        text = _extract_pdf(data)
    elif suffix in (".docx", ".doc"):
        if suffix == ".doc":
            raise FileParseError(
                "Legacy .doc is not supported. Please upload a .docx or .pdf file."
            )
        text = _extract_docx(data)
    else:
        raise FileParseError(f"Unsupported file type: {suffix}. Use PDF or DOCX.")

    if not text:
        raise FileParseError("No readable text could be extracted from the file.")
    return text


def extract_text_from_path(path: str) -> str:
    """Convenience wrapper for tests / CLI usage."""
    with open(path, "rb") as handle:
        return extract_text_from_bytes(handle.read(), Path(path).name)