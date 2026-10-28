"""Resume file parsing utilities for PDF and DOCX uploads."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Optional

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
    paragraphs = [p.text for p in document.paragraphs if p.text and p.text.strip()]
    # Also pull text from tables, which resumes frequently use.
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                cell_text = cell.text.strip()
                if cell_text:
                    paragraphs.append(cell_text)
    return "\n".join(paragraphs).strip()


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