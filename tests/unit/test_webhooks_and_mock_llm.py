"""Unit tests for HMAC webhook signatures, outbound dispatch, and GroundedMockLLM."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from graph_intake.connectors.webhook_dispatcher import OutboundWebhookDispatcher
from graph_intake.core.config import Settings
from graph_intake.core.security import sign_webhook_payload, verify_webhook_signature
from graph_intake.domain import NormalizedAttachment
from graph_intake.rag.query_engine import GroundedMockLLM


def test_hmac_signing_and_verification() -> None:
    """Verify HMAC-SHA256 signature generation and tamper detection."""
    body = b'{"event":"intake.document.received"}'
    sig = sign_webhook_payload("super-secret", body)
    assert sig.startswith("sha256=")
    assert verify_webhook_signature("super-secret", body, sig) is True
    assert verify_webhook_signature("wrong-secret", body, sig) is False
    assert verify_webhook_signature("super-secret", b"{}", sig) is False


@pytest.mark.asyncio
async def test_outbound_webhook_dispatcher_signs_pdf_contracts() -> None:
    """Verify contract attachments emit signed JSON payloads and non-contracts are skipped."""
    captured: list[tuple[bytes, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.content, request.headers["X-GraphIntake-Signature"]))
        return httpx.Response(202, json={"received": True})

    settings = Settings(
        outbound_webhook_url="https://workflow.local/hooks/intake",
        outbound_webhook_secret="hmac-key-123",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        dispatcher = OutboundWebhookDispatcher(settings=settings, http_client=client)

        pdf_att = NormalizedAttachment(
            filename="Mutual_NDA_v3.pdf",
            content_type="application/pdf",
            content_bytes=b"pdf-bytes",
            sha256="abc123",
            size_bytes=9,
        )
        sent = await dispatcher.dispatch_document_received(
            tenant_id=uuid.uuid4(),
            matter_ref="MATTER-1042",
            message_id=uuid.uuid4(),
            sender_email="counsel@counterparty.example",
            attachment=pdf_att,
        )
        assert sent is True
        assert len(captured) == 1
        raw_body, sig = captured[0]
        assert verify_webhook_signature("hmac-key-123", raw_body, sig) is True
        parsed = json.loads(raw_body.decode("utf-8"))
        assert parsed["event"] == "intake.document.received"
        assert parsed["attachment"]["filename"] == "Mutual_NDA_v3.pdf"

        txt_att = NormalizedAttachment(
            filename="signature.txt",
            content_type="text/plain",
            content_bytes=b"regards",
            sha256="def456",
            size_bytes=7,
        )
        skipped = await dispatcher.dispatch_document_received(
            tenant_id=uuid.uuid4(),
            matter_ref="MATTER-1042",
            message_id=uuid.uuid4(),
            sender_email="counsel@counterparty.example",
            attachment=txt_att,
        )
        assert skipped is False


def test_grounded_mock_llm_synthesizes_context() -> None:
    """Verify GroundedMockLLM extracts retrieved context lines deterministically."""
    llm = GroundedMockLLM()
    prompt = (
        "Context information is below.\n"
        "---------------------\n"
        "Liability cap is USD 500,000.\n"
        "---------------------\n"
        "Given the context information and not prior knowledge, answer the query.\n"
        "Query: What is the liability cap?\n"
    )
    resp = llm.complete(prompt)
    assert "USD 500,000" in resp.text
