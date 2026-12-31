"""Integration tests for PostgreSQL schema, Alembic migrations, and idempotent checkpoints."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from graph_intake.core.config import get_settings
from graph_intake.db.repositories import IntakeRepository


@pytest.mark.asyncio
async def test_alembic_upgrade_and_idempotent_checkpoints() -> None:
    """Verify Alembic migration, pgvector extension, message deduplication, and delta_link."""
    settings = get_settings()
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", settings.sync_database_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_async_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    tenant_id = uuid.uuid4()
    unique_email = f"intake-{uuid.uuid4().hex[:8]}@firm.example"

    try:
        async with session_factory() as session:
            ext = await session.scalar(
                text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
            )
            assert ext == "vector"

            repo = IntakeRepository(session)
            mailbox = await repo.register_mailbox(
                tenant_id=tenant_id,
                email_address=unique_email,
                provider="msgraph",
            )
            thread = await repo.get_or_create_thread(
                tenant_id=tenant_id,
                mailbox_id=mailbox.id,
                conversation_id="conv-100",
                subject="[MATTER-1042] MSA Draft",
                matter_ref="MATTER-1042",
            )

            msg1, created1 = await repo.create_message_if_new(
                thread_id=thread.id,
                mailbox_id=mailbox.id,
                external_message_id="ext-1",
                internet_message_id="<msg-100@firm.example>",
                sender_email="client@acme.example",
                body_text="Attached is the updated MSA.",
                received_at=datetime.now(UTC),
            )
            assert created1 is True

            # Re-delivering the exact internet_message_id must not create a duplicate row.
            msg2, created2 = await repo.create_message_if_new(
                thread_id=thread.id,
                mailbox_id=mailbox.id,
                external_message_id="ext-1-retry",
                internet_message_id="<msg-100@firm.example>",
                sender_email="client@acme.example",
                body_text="Attached is the updated MSA.",
                received_at=datetime.now(UTC),
            )
            assert created2 is False
            assert msg2.id == msg1.id

            checkpoint = await repo.update_checkpoint(
                mailbox.id, delta_link="http://mock-graph/delta?deltatoken=1"
            )
            assert checkpoint.delta_link == "http://mock-graph/delta?deltatoken=1"
            await session.commit()

        async with session_factory() as verify_session:
            verify_repo = IntakeRepository(verify_session)
            loaded_cp = await verify_repo.get_checkpoint(mailbox.id)
            assert loaded_cp is not None
            assert loaded_cp.delta_link == "http://mock-graph/delta?deltatoken=1"
    finally:
        await engine.dispose()
