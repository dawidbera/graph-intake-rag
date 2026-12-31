"""Integration tests for Microsoft Graph delta sync, webhooks, and thread listing."""

from __future__ import annotations

import uuid

import httpx
import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport

from graph_intake.core.config import get_settings
from graph_intake.main import create_app


@pytest.mark.asyncio
async def test_graph_webhook_validation_and_idempotent_delta_sync() -> None:
    """Verify Graph validationToken handshake, webhook sync, and zero-duplicate re-sync."""
    settings = get_settings()
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", settings.sync_database_url)
    command.upgrade(alembic_cfg, "head")

    async with httpx.AsyncClient(base_url=settings.graph_authority_url, timeout=5.0) as mg:
        reset_resp = await mg.post("/_mock/reset")
        assert reset_resp.status_code == 200

        mailbox_addr = f"intake-{uuid.uuid4().hex[:8]}@firm.example"
        seed_resp = await mg.post(
            "/_mock/seed",
            json={
                "mailbox": mailbox_addr,
                "messages": [
                    {
                        "id": f"msg-{uuid.uuid4().hex[:8]}",
                        "conversation_id": "conv-nda-1",
                        "internet_message_id": f"<{uuid.uuid4().hex}@counterparty.example>",
                        "subject": "[MATTER-1042] Mutual NDA Redline",
                        "sender_email": "counsel@counterparty.example",
                        "body_text": "Please find attached the revised Mutual NDA.",
                        "attachments": [
                            {
                                "name": "Mutual_NDA_v3.pdf",
                                "content_type": "application/pdf",
                                "text_content": "Liability cap is USD 500,000.",
                            }
                        ],
                    }
                ],
            },
        )
        assert seed_resp.status_code == 200

    app = create_app()
    tenant_id = str(uuid.uuid4())

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        # 1. Graph validationToken handshake echoes exact token in text/plain.
        val_resp = await api.post("/api/v1/webhooks/graph?validationToken=abc-123-xyz")
        assert val_resp.status_code == 200
        assert val_resp.text == "abc-123-xyz"

        # 2. Register mailbox.
        mb_resp = await api.post(
            "/api/v1/mailboxes",
            json={
                "tenant_id": tenant_id,
                "email_address": mailbox_addr,
                "provider": "msgraph",
            },
        )
        assert mb_resp.status_code == 201
        mailbox_id = mb_resp.json()["id"]

        # 3. Webhook change notification triggers incremental delta sync.
        hook_resp = await api.post(
            "/api/v1/webhooks/graph",
            json={
                "value": [
                    {
                        "changeType": "created",
                        "resource": f"Users/{mailbox_addr}/Messages/msg-1",
                    }
                ]
            },
        )
        assert hook_resp.status_code == 202
        assert hook_resp.json()["synced_mailboxes"] == 1
        assert hook_resp.json()["synced_messages"] == 1

        # 4. Re-triggering sync with same deltaLink yields zero new messages.
        resync_resp = await api.post(
            "/api/v1/sync/trigger",
            json={"mailbox_id": mailbox_id},
        )
        assert resync_resp.status_code == 200
        assert resync_resp.json()["synced_messages"] == 0

        # 5. Thread appears under tenant_id and MATTER-1042.
        threads_resp = await api.get(
            "/api/v1/threads",
            params={"tenant_id": tenant_id, "matter_ref": "MATTER-1042"},
        )
        assert threads_resp.status_code == 200
        data = threads_resp.json()
        assert data["total"] == 1
        assert data["items"][0]["matter_ref"] == "MATTER-1042"
