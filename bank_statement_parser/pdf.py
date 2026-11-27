"""Bounded text extraction from local PDFs; no OCR or external services."""

from __future__ import annotations

import io
import logging
from pathlib import Path

from pypdf import PdfReader


MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PAGES = 40
MAX_PAGE_TEXT = 20_000
MAX_TOTAL_TEXT = 200_000
MAX_CONTENT_BYTES = 5 * 1024 * 1024


class PDFError(ValueError):
    pass


def read_pdf_bytes(path) -> bytes:
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_PDF_BYTES + 1)
    except OSError:
        raise PDFError("Could not read the input PDF.") from None
    if len(data) > MAX_PDF_BYTES:
        raise PDFError("Input PDF exceeds the 20 MiB limit.")
    if not data.startswith(b"%PDF-"):
        raise PDFError("Input is not a PDF file.")
    return data


def extract_pdf_bytes(data: bytes, password=None) -> list[str]:
    if len(data) > MAX_PDF_BYTES:
        raise PDFError("Input PDF exceeds the 20 MiB limit.")
    # pypdf can log snippets from malformed documents. Avoid routing them to
    # application output, where statement details could be exposed.
    logger = logging.getLogger("pypdf")
    previous_disabled = logger.disabled
    previous_propagate = logger.propagate
    quiet_handler = logging.NullHandler()
    logger.addHandler(quiet_handler)
    logger.disabled = True
    logger.propagate = False
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            if password is None:
                raise PDFError("This PDF is encrypted. Supply its password locally.")
            if not reader.decrypt(password):
                raise PDFError("The PDF password was not accepted.")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise PDFError("PDF must contain between 1 and 40 pages.")
        pages = []
        total = 0
        for index, page in enumerate(reader.pages, 1):
            contents = page.get_contents()
            if contents is not None and len(contents.get_data()) > MAX_CONTENT_BYTES:
                raise PDFError(f"Page {index} exceeds the decompressed PDF content limit.")
            text = page.extract_text(extraction_mode="layout") or ""
            if not text.strip():
                raise PDFError(f"Page {index} has no extractable text. Scanned PDFs require local OCR before parsing.")
            if len(text) > MAX_PAGE_TEXT:
                raise PDFError(f"Page {index} exceeds the 20,000-character text limit.")
            total += len(text)
            if total > MAX_TOTAL_TEXT:
                raise PDFError("PDF exceeds the 200,000-character total text limit.")
            pages.append(text)
        return pages
    except PDFError:
        raise
    except Exception:
        raise PDFError("Could not extract this PDF. Check that it is valid and uses supported encryption.") from None
    finally:
        logger.disabled = previous_disabled
        logger.propagate = previous_propagate
        logger.removeHandler(quiet_handler)


def read_pdf(path, password=None) -> list[str]:
    return extract_pdf_bytes(read_pdf_bytes(path), password=password)
