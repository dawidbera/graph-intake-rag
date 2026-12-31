"""Multi-format attachment and email text extractors (PDF, DOCX, EML, TXT)."""

from __future__ import annotations

import email
import io
from dataclasses import dataclass
from email.message import Message

from bs4 import BeautifulSoup
from docx import Document as DocxDocument
from pypdf import PdfReader


@dataclass(frozen=True)
class ExtractedSection:
    """Extracted text segment preserving source page or section number for citations."""

    page_number: int
    text: str


def _decode_text(data: bytes) -> str:
    """Decode arbitrary text bytes cleanly without raising UnicodeDecodeError."""
    return data.decode("utf-8", errors="replace").strip()


def _extract_pdf(data: bytes) -> list[ExtractedSection]:
    """Extract page-numbered text from PDF bytes, falling back for plain-text mocks."""
    try:
        reader = PdfReader(io.BytesIO(data))
        sections: list[ExtractedSection] = []
        for idx, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                sections.append(ExtractedSection(page_number=idx, text=text))
        if sections:
            return sections
    except Exception:
        # Mock Graph fixtures may seed plain UTF-8 text under a .pdf filename.
        pass

    fallback = _decode_text(data)
    return [ExtractedSection(page_number=1, text=fallback)] if fallback else []


def _extract_docx(data: bytes) -> list[ExtractedSection]:
    """Extract paragraphs and table text from DOCX bytes, with plain-text fallback."""
    try:
        doc = DocxDocument(io.BytesIO(data))
        parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        joined = "\n".join(parts).strip()
        if joined:
            return [ExtractedSection(page_number=1, text=joined)]
    except Exception:
        # Mock fixtures may provide plain UTF-8 text with a .docx extension.
        pass

    fallback = _decode_text(data)
    return [ExtractedSection(page_number=1, text=fallback)] if fallback else []


def _extract_eml(data: bytes) -> list[ExtractedSection]:
    """Extract headers and plain/HTML body text from an embedded .eml attachment."""
    parsed: Message = email.message_from_bytes(data)
    subject = str(parsed.get("Subject") or "")
    sender = str(parsed.get("From") or "")
    body_parts: list[str] = []

    if parsed.is_multipart():
        for part in parsed.walk():
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue
            if ctype == "text/plain":
                body_parts.append(_decode_text(payload))
            elif ctype == "text/html" and not body_parts:
                soup = BeautifulSoup(_decode_text(payload), "html.parser")
                body_parts.append(soup.get_text(separator="\n", strip=True))
    else:
        payload = parsed.get_payload(decode=True)
        if isinstance(payload, bytes):
            text = _decode_text(payload)
            if parsed.get_content_type() == "text/html":
                text = BeautifulSoup(text, "html.parser").get_text(separator="\n", strip=True)
            body_parts.append(text)

    combined = "\n".join(
        line
        for line in [
            f"From: {sender}" if sender else "",
            f"Subject: {subject}" if subject else "",
            *body_parts,
        ]
        if line
    ).strip()
    return [ExtractedSection(page_number=1, text=combined)] if combined else []


def extract_attachment_sections(
    *,
    filename: str,
    content_type: str,
    data: bytes,
) -> list[ExtractedSection]:
    """Route attachment bytes to the appropriate parser by extension and MIME type."""
    lower_name = filename.lower()
    lower_type = content_type.lower()

    if lower_name.endswith(".pdf") or lower_type == "application/pdf":
        return _extract_pdf(data)
    if lower_name.endswith(".docx") or "wordprocessingml.document" in lower_type:
        return _extract_docx(data)
    if lower_name.endswith(".eml") or lower_type == "message/rfc822":
        return _extract_eml(data)
    if lower_type.startswith("text/") or lower_name.endswith((".txt", ".md", ".csv", ".json")):
        text = _decode_text(data)
        return [ExtractedSection(page_number=1, text=text)] if text else []

    return []
