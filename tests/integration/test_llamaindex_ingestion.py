"""Integration tests for LlamaIndex ingestion into PGVectorStore and idempotency."""

from __future__ import annotations

import io
import uuid

import httpx
import pytest
from alembic import command
from alembic.config import Config
from docx import Document as DocxDocument
from httpx import ASGITransport
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from graph_intake.core.config import get_settings
from graph_intake.main import create_app


def _build_docx_bytes(paragraph: str) -> bytes:
    """Create valid DOCX binary bytes in memory for integration testing."""
    buf = io.BytesIO()
    doc = DocxDocument()
    doc.add_paragraph(paragraph)
    doc.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_sync_ingests_llamaindex_nodes_idempotently() -> None:
    """Verify email + DOCX attachment sync creates PGVectorStore nodes with tenant metadata."""
    import base64

    settings = get_settings()
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", settings.sync_database_url)
    command.upgrade(alembic_cfg, "head")

    docx_b64 = base64.b64encode(
        _build_docx_bytes("Section 9.2 caps aggregate liability at USD 750,000.")
    ).decode("ascii")

    mailbox_addr = f"rag-{uuid.uuid4().hex[:8]}@firm.example"
    tenant_id = str(uuid.uuid4())

    async with httpx.AsyncClient(base_url=settings.graph_authority_url, timeout=5.0) as mg:
        await mg.post("/_mock/reset")
        await mg.post(
            "/_mock/seed",
            json={
                "mailbox": mailbox_addr,
                "messages": [
                    {
                        "id": f"msg-{uuid.uuid4().hex[:8]}",
                        "conversation_id": "conv-rag-1",
                        "internet_message_id": f"<{uuid.uuid4().hex}@firm.example>",
                        "subject": "[MATTER-5050] Supply Agreement Draft",
                        "sender_email": "vendor@supplier.example",
                        "body_text": "Please confirm if section 9.2 liability cap is acceptable.",
                        "attachments": [
                            {
                                "name": "Supply_Agreement_v2.docx",
                                "content_type": (
                                    "application/vnd.openxmlformats-officedocument"
                                    ".wordprocessingml.document"
                                ),
                                "content_base64": docx_b64,
                            }
                        ],
                    }
                ],
            },
        )

    app = create_app()
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        mb = await api.post(
            "/api/v1/mailboxes",
            json={"tenant_id": tenant_id, "email_address": mailbox_addr, "provider": "msgraph"},
        )
        assert mb.status_code == 201
        mailbox_id = mb.json()["id"]

        sync1 = await api.post("/api/v1/sync/trigger", json={"mailbox_id": mailbox_id})
        assert sync1.status_code == 200
        assert sync1.json()["synced_messages"] == 1
        assert sync1.json()["indexed_attachments"] == 1

        # Re-sync produces zero additional messages or re-indexed attachments.
        sync2 = await api.post("/api/v1/sync/trigger", json={"mailbox_id": mailbox_id})
        assert sync2.status_code == 200
        assert sync2.json()["synced_messages"] == 0
        assert sync2.json()["indexed_attachments"] == 0

    engine = create_async_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with session_factory() as session:
            count = await session.scalar(
                text(
                    "SELECT COUNT(*) FROM data_llamaindex_intake_nodes "
                    "WHERE metadata_->>'tenant_id' = :tid"
                ),
                {"tid": tenant_id},
            )
            assert count is not None and count >= 2
    finally:
        await engine.dispose()
