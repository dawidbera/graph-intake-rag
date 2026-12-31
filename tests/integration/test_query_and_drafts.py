"""Integration tests for tenant-isolated queries, grounded drafts, and HMAC webhooks."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport

from graph_intake.api.deps import get_webhook_dispatcher
from graph_intake.connectors.webhook_dispatcher import OutboundWebhookDispatcher
from graph_intake.core.config import Settings, get_settings
from graph_intake.core.security import verify_webhook_signature
from graph_intake.main import create_app


@pytest.mark.asyncio
async def test_grounded_query_cross_tenant_isolation_drafts_and_webhooks() -> None:
    """Verify tenant isolation, grounded citations, Graph createReply, and signed webhooks."""
    settings = get_settings()
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", settings.sync_database_url)
    command.upgrade(alembic_cfg, "head")

    tenant_a = str(uuid.uuid4())
    tenant_b = str(uuid.uuid4())
    mailbox_a = f"alpha-{uuid.uuid4().hex[:8]}@firm.example"
    mailbox_b = f"beta-{uuid.uuid4().hex[:8]}@firm.example"

    async with httpx.AsyncClient(base_url=settings.graph_authority_url, timeout=5.0) as mg:
        await mg.post("/_mock/reset")
        await mg.post(
            "/_mock/seed",
            json={
                "mailbox": mailbox_a,
                "messages": [
                    {
                        "id": f"msg-a-{uuid.uuid4().hex[:6]}",
                        "conversation_id": "conv-a-1",
                        "internet_message_id": f"<{uuid.uuid4().hex}@alpha.example>",
                        "subject": "[MATTER-8801] Alpha NDA Terms",
                        "sender_email": "counsel@alpha-partner.example",
                        "body_text": "Please review Alpha confidentiality survival period.",
                        "attachments": [
                            {
                                "name": "Alpha_NDA_v3.pdf",
                                "content_type": "application/pdf",
                                "text_content": (
                                    "Alpha confidentiality obligations survive for 7 years "
                                    "with an aggregate cap of USD 950,000."
                                ),
                            }
                        ],
                    }
                ],
            },
        )
        await mg.post(
            "/_mock/seed",
            json={
                "mailbox": mailbox_b,
                "messages": [
                    {
                        "id": f"msg-b-{uuid.uuid4().hex[:6]}",
                        "conversation_id": "conv-b-1",
                        "internet_message_id": f"<{uuid.uuid4().hex}@beta.example>",
                        "subject": "[MATTER-9902] Beta Merger Memo",
                        "sender_email": "counsel@beta-partner.example",
                        "body_text": "Project Phoenix acquisition price is EUR 42,000,000.",
                        "attachments": [
                            {
                                "name": "Beta_Merger.pdf",
                                "content_type": "application/pdf",
                                "text_content": "Project Phoenix exclusivity runs until Q4.",
                            }
                        ],
                    }
                ],
            },
        )

    webhook_events: list[tuple[bytes, str]] = []

    def _webhook_handler(request: httpx.Request) -> httpx.Response:
        webhook_events.append((request.content, request.headers["X-GraphIntake-Signature"]))
        return httpx.Response(202, json={"ok": True})

    webhook_client = httpx.AsyncClient(transport=httpx.MockTransport(_webhook_handler))
    webhook_settings = Settings(
        outbound_webhook_url="https://lexflow.local/webhooks/intake",
        outbound_webhook_secret="test-hmac-secret",
    )

    app = create_app()
    app.dependency_overrides[get_webhook_dispatcher] = lambda: OutboundWebhookDispatcher(
        settings=webhook_settings, http_client=webhook_client
    )

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as api:
            mb_a = await api.post(
                "/api/v1/mailboxes",
                json={"tenant_id": tenant_a, "email_address": mailbox_a, "provider": "msgraph"},
            )
            mb_b = await api.post(
                "/api/v1/mailboxes",
                json={"tenant_id": tenant_b, "email_address": mailbox_b, "provider": "msgraph"},
            )
            assert mb_a.status_code == 201
            assert mb_b.status_code == 201

            sync_a = await api.post("/api/v1/sync/trigger", json={"mailbox_id": mb_a.json()["id"]})
            sync_b = await api.post("/api/v1/sync/trigger", json={"mailbox_id": mb_b.json()["id"]})
            assert sync_a.status_code == 200
            assert sync_b.status_code == 200

            # Outbound HMAC webhooks fired for both PDF attachments.
            assert len(webhook_events) == 2
            for raw_body, sig in webhook_events:
                assert verify_webhook_signature("test-hmac-secret", raw_body, sig) is True
                assert json.loads(raw_body.decode("utf-8"))["event"] == "intake.document.received"

            # Query tenant A returns Alpha NDA citation and never leaks Beta Project Phoenix.
            q_a = await api.post(
                "/api/v1/query",
                json={
                    "tenant_id": tenant_a,
                    "matter_ref": "MATTER-8801",
                    "query": "What is the confidentiality survival period and aggregate cap?",
                    "top_k": 5,
                },
            )
            assert q_a.status_code == 200
            q_a_body = q_a.json()
            assert "950,000" in q_a_body["answer"] or "7 years" in q_a_body["answer"]
            assert any(c["filename"] == "Alpha_NDA_v3.pdf" for c in q_a_body["citations"])
            assert "Phoenix" not in q_a_body["answer"]

            # Querying tenant B must never return Alpha citations.
            q_b = await api.post(
                "/api/v1/query",
                json={
                    "tenant_id": tenant_b,
                    "query": "Alpha confidentiality obligations 950,000",
                    "top_k": 5,
                },
            )
            assert q_b.status_code == 200
            assert all(c["filename"] != "Alpha_NDA_v3.pdf" for c in q_b.json()["citations"])

            # Generate grounded draft reply and persist in Mock Graph drafts.
            threads_a = await api.get("/api/v1/threads", params={"tenant_id": tenant_a})
            thread_a_id = threads_a.json()["items"][0]["id"]
            draft_resp = await api.post(
                f"/api/v1/threads/{thread_a_id}/draft-reply",
                json={
                    "instructions": "Confirm acceptance of the 7-year confidentiality survival.",
                    "save_to_graph_drafts": True,
                },
            )
            assert draft_resp.status_code == 201
            draft_data = draft_resp.json()
            assert draft_data["external_draft_id"] is not None
            assert "Alpha_NDA_v3.pdf" in draft_data["body"]
            assert len(draft_data["citations"]) >= 1

        async with httpx.AsyncClient(base_url=settings.graph_authority_url, timeout=5.0) as mg:
            mock_drafts = await mg.get("/_mock/drafts")
            assert mock_drafts.status_code == 200
            assert mock_drafts.json()["total"] == 1
    finally:
        await webhook_client.aclose()
