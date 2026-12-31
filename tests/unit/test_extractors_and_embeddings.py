"""Unit tests for document extractors and deterministic embeddings."""

from __future__ import annotations

import io
import math

from docx import Document as DocxDocument

from graph_intake.rag.embeddings import DeterministicHashEmbedding
from graph_intake.rag.extractors import extract_attachment_sections


def test_extract_docx_and_eml_and_pdf_fallback() -> None:
    """Verify DOCX paragraph/table extraction, EML parsing, and PDF mock fallback."""
    buf = io.BytesIO()
    doc = DocxDocument()
    doc.add_paragraph("Limitation of Liability: USD 250,000.")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Governing Law"
    table.rows[0].cells[1].text = "New York"
    doc.save(buf)

    docx_sections = extract_attachment_sections(
        filename="MSA_Redline.docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        data=buf.getvalue(),
    )
    assert len(docx_sections) == 1
    assert "Limitation of Liability: USD 250,000." in docx_sections[0].text
    assert "Governing Law | New York" in docx_sections[0].text

    eml_bytes = (
        b"From: sender@example.com\r\n"
        b"Subject: Attached Clause\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Notice period is 30 days."
    )
    eml_sections = extract_attachment_sections(
        filename="forwarded.eml",
        content_type="message/rfc822",
        data=eml_bytes,
    )
    assert len(eml_sections) == 1
    assert "Notice period is 30 days." in eml_sections[0].text

    pdf_sections = extract_attachment_sections(
        filename="mock_nda.pdf",
        content_type="application/pdf",
        data=b"Confidentiality survival period is five years.",
    )
    assert len(pdf_sections) == 1
    assert "five years" in pdf_sections[0].text


def test_deterministic_hash_embedding_similarity() -> None:
    """Verify deterministic unit-norm vectors score overlapping legal terms higher."""
    embedder = DeterministicHashEmbedding(embed_dim=384)
    q = embedder.get_query_embedding("indemnification liability cap")
    v_match = embedder.get_text_embedding("Section 4 sets the indemnification liability cap.")
    v_other = embedder.get_text_embedding("Lunch menu includes pasta and salad.")

    assert len(q) == 384
    assert math.isclose(sum(x * x for x in q), 1.0, rel_tol=1e-5)
    sim_match = sum(a * b for a, b in zip(q, v_match, strict=True))
    sim_other = sum(a * b for a, b in zip(q, v_other, strict=True))
    assert sim_match > sim_other
