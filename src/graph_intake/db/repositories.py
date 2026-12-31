"""Repository layer providing idempotent message persistence and atomic checkpointing."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from graph_intake.db.models import (
    Attachment,
    AuditEvent,
    DraftReply,
    EmailMessage,
    EmailThread,
    Mailbox,
    SyncCheckpoint,
)


class IntakeRepository:
    """Encapsulates transactional database operations for GraphIntake RAG."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def register_mailbox(
        self,
        tenant_id: uuid.UUID,
        email_address: str,
        provider: str = "msgraph",
        matter_rules: dict[str, Any] | None = None,
    ) -> Mailbox:
        """Create a mailbox (and initial empty checkpoint) or return existing record."""
        normalized = email_address.strip().lower()
        existing = await self.session.scalar(
            select(Mailbox).where(Mailbox.email_address == normalized)
        )
        if existing is not None:
            if matter_rules is not None:
                existing.matter_rules = matter_rules
            await self.session.flush()
            return existing

        mailbox = Mailbox(
            tenant_id=tenant_id,
            email_address=normalized,
            provider=provider,
            matter_rules=matter_rules,
            active=True,
        )
        self.session.add(mailbox)
        await self.session.flush()
        self.session.add(SyncCheckpoint(mailbox_id=mailbox.id))
        await self.session.flush()
        return mailbox

    async def get_mailbox(self, mailbox_id: uuid.UUID) -> Mailbox | None:
        """Fetch a mailbox by primary key."""
        result = await self.session.execute(select(Mailbox).where(Mailbox.id == mailbox_id))
        return result.scalar_one_or_none()

    async def get_mailbox_by_email(self, email_address: str) -> Mailbox | None:
        """Fetch a mailbox by normalized email address."""
        result = await self.session.execute(
            select(Mailbox).where(Mailbox.email_address == email_address.strip().lower())
        )
        return result.scalar_one_or_none()

    async def get_checkpoint(self, mailbox_id: uuid.UUID) -> SyncCheckpoint | None:
        """Return the synchronization checkpoint for a mailbox."""
        result = await self.session.execute(
            select(SyncCheckpoint).where(SyncCheckpoint.mailbox_id == mailbox_id)
        )
        return result.scalar_one_or_none()

    async def update_checkpoint(
        self,
        mailbox_id: uuid.UUID,
        *,
        delta_link: str | None = None,
        last_imap_uid: int | None = None,
    ) -> SyncCheckpoint:
        """Atomically update sync checkpoint cursors within the caller's transaction."""
        checkpoint = await self.get_checkpoint(mailbox_id)
        now = datetime.now(UTC)
        if checkpoint is None:
            checkpoint = SyncCheckpoint(
                mailbox_id=mailbox_id,
                delta_link=delta_link,
                last_imap_uid=last_imap_uid,
                last_synced_at=now,
            )
            self.session.add(checkpoint)
        else:
            if delta_link is not None:
                checkpoint.delta_link = delta_link
            if last_imap_uid is not None:
                checkpoint.last_imap_uid = last_imap_uid
            checkpoint.last_synced_at = now
        await self.session.flush()
        return checkpoint

    async def get_or_create_thread(
        self,
        *,
        tenant_id: uuid.UUID,
        mailbox_id: uuid.UUID,
        conversation_id: str,
        subject: str,
        matter_ref: str | None = None,
    ) -> EmailThread:
        """Fetch or create a conversation thread, filling matter_ref if newly matched."""
        thread = await self.session.scalar(
            select(EmailThread).where(
                EmailThread.mailbox_id == mailbox_id,
                EmailThread.conversation_id == conversation_id,
            )
        )
        if thread is not None:
            if matter_ref is not None and thread.matter_ref is None:
                thread.matter_ref = matter_ref
            thread.updated_at = datetime.now(UTC)
            await self.session.flush()
            return thread

        thread = EmailThread(
            tenant_id=tenant_id,
            mailbox_id=mailbox_id,
            conversation_id=conversation_id,
            matter_ref=matter_ref,
            subject=subject,
        )
        self.session.add(thread)
        await self.session.flush()
        return thread

    async def create_message_if_new(
        self,
        *,
        thread_id: uuid.UUID,
        mailbox_id: uuid.UUID,
        external_message_id: str,
        internet_message_id: str,
        sender_email: str,
        body_text: str,
        received_at: datetime,
    ) -> tuple[EmailMessage, bool]:
        """Insert an email message idempotently using (mailbox_id, internet_message_id).

        Uses a savepoint so concurrent or replayed deliveries never abort the outer
        synchronization transaction.
        """
        existing = await self.session.scalar(
            select(EmailMessage).where(
                EmailMessage.mailbox_id == mailbox_id,
                EmailMessage.internet_message_id == internet_message_id,
            )
        )
        if existing is not None:
            return existing, False

        message = EmailMessage(
            thread_id=thread_id,
            mailbox_id=mailbox_id,
            external_message_id=external_message_id,
            internet_message_id=internet_message_id,
            sender_email=sender_email,
            body_text=body_text,
            received_at=received_at,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(message)
                await self.session.flush()
            return message, True
        except IntegrityError:
            # Another concurrent worker won the race inside the unique constraint.
            winner = await self.session.scalar(
                select(EmailMessage).where(
                    EmailMessage.mailbox_id == mailbox_id,
                    EmailMessage.internet_message_id == internet_message_id,
                )
            )
            assert winner is not None
            return winner, False

    async def create_attachment_if_new(
        self,
        *,
        message_id: uuid.UUID,
        filename: str,
        content_type: str,
        sha256: str,
        size_bytes: int,
    ) -> tuple[Attachment, bool]:
        """Persist attachment metadata idempotently for a given message."""
        existing = await self.session.scalar(
            select(Attachment).where(
                Attachment.message_id == message_id,
                Attachment.sha256 == sha256,
                Attachment.filename == filename,
            )
        )
        if existing is not None:
            return existing, False

        attachment = Attachment(
            message_id=message_id,
            filename=filename,
            content_type=content_type,
            sha256=sha256,
            size_bytes=size_bytes,
            index_status="pending",
        )
        self.session.add(attachment)
        await self.session.flush()
        return attachment, True

    async def mark_attachment_indexed(
        self, attachment_id: uuid.UUID, status: str = "indexed"
    ) -> None:
        """Update an attachment's indexing status and completion timestamp."""
        attachment = await self.session.scalar(
            select(Attachment).where(Attachment.id == attachment_id)
        )
        if attachment is not None:
            attachment.index_status = status
            attachment.indexed_at = datetime.now(UTC) if status == "indexed" else None
            await self.session.flush()

    async def get_thread(self, thread_id: uuid.UUID) -> EmailThread | None:
        """Fetch a thread with eager-loaded messages and mailbox."""
        result = await self.session.execute(
            select(EmailThread)
            .options(selectinload(EmailThread.messages), selectinload(EmailThread.mailbox))
            .where(EmailThread.id == thread_id)
        )
        return result.scalar_one_or_none()

    async def list_threads(
        self,
        *,
        tenant_id: uuid.UUID,
        matter_ref: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EmailThread], int]:
        """List threads strictly scoped to tenant_id with optional matter_ref filter."""
        filters = [EmailThread.tenant_id == tenant_id]
        if matter_ref is not None:
            filters.append(EmailThread.matter_ref == matter_ref)

        total = int(
            await self.session.scalar(select(func.count(EmailThread.id)).where(*filters)) or 0
        )
        rows = (
            await self.session.scalars(
                select(EmailThread)
                .where(*filters)
                .order_by(EmailThread.updated_at.desc())
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return list(rows), total

    async def create_draft_reply(
        self,
        *,
        thread_id: uuid.UUID,
        draft_body: str,
        citations: list[dict[str, Any]],
        external_draft_id: str | None = None,
        status: str = "generated",
    ) -> DraftReply:
        """Persist a generated draft reply and its source citations."""
        draft = DraftReply(
            thread_id=thread_id,
            external_draft_id=external_draft_id,
            draft_body=draft_body,
            citations=citations,
            status=status,
        )
        self.session.add(draft)
        await self.session.flush()
        return draft

    async def record_audit_event(
        self,
        *,
        tenant_id: uuid.UUID,
        event_type: str,
        details: dict[str, Any],
        mailbox_id: uuid.UUID | None = None,
    ) -> AuditEvent:
        """Append an immutable audit log entry."""
        event = AuditEvent(
            tenant_id=tenant_id,
            mailbox_id=mailbox_id,
            event_type=event_type,
            details=details,
        )
        self.session.add(event)
        await self.session.flush()
        return event
