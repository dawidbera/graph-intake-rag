"""Synchronization service coordinating Graph/IMAP fetch, matter routing, and checkpoints."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from graph_intake.connectors.graph_client import GraphClient
from graph_intake.connectors.imap_client import ImapClient
from graph_intake.connectors.matter_router import MatterRouter
from graph_intake.connectors.webhook_dispatcher import OutboundWebhookDispatcher
from graph_intake.core.telemetry import SYNC_MESSAGES_TOTAL
from graph_intake.db.models import Attachment, EmailMessage, EmailThread
from graph_intake.db.repositories import IntakeRepository
from graph_intake.domain import (
    MailboxNotFoundError,
    NormalizedAttachment,
    NormalizedMessage,
    SyncSummary,
)

# Async hook invoked for each newly inserted message and its attachments (wired to RAG in M4).
MessageIngestHook = Callable[
    [EmailThread, EmailMessage, NormalizedMessage, list[tuple[Attachment, NormalizedAttachment]]],
    Awaitable[int],
]


class SyncService:
    """Orchestrates idempotent mailbox synchronization across Graph and IMAP connectors."""

    def __init__(
        self,
        session: AsyncSession,
        graph_client: GraphClient,
        imap_client: ImapClient | None = None,
        matter_router: MatterRouter | None = None,
        ingest_hook: MessageIngestHook | None = None,
        webhook_dispatcher: OutboundWebhookDispatcher | None = None,
    ) -> None:
        self._session = session
        self._repo = IntakeRepository(session)
        self._graph_client = graph_client
        self._imap_client = imap_client
        self._matter_router = matter_router or MatterRouter()
        self._ingest_hook = ingest_hook
        self._webhook_dispatcher = webhook_dispatcher

    async def sync_mailbox(self, mailbox_id: uuid.UUID) -> SyncSummary:
        """Run an incremental sync cycle and commit checkpoints only after persistence succeeds."""
        mailbox = await self._repo.get_mailbox(mailbox_id)
        if mailbox is None:
            raise MailboxNotFoundError(f"Mailbox {mailbox_id} not found")

        checkpoint = await self._repo.get_checkpoint(mailbox.id)
        if mailbox.provider == "imap":
            if self._imap_client is None:
                raise RuntimeError("IMAP client is not configured")
            batch = await self._imap_client.fetch_since_uid(
                mailbox.email_address,
                last_imap_uid=checkpoint.last_imap_uid if checkpoint else None,
            )
        else:
            batch = await self._graph_client.fetch_delta(
                mailbox.email_address,
                delta_link=checkpoint.delta_link if checkpoint else None,
            )

        synced_count = 0
        duplicates_skipped = 0
        indexed_attachments = 0

        for msg in batch.messages:
            matter_ref = self._matter_router.resolve_matter_ref(
                subject=msg.subject,
                sender_email=msg.sender_email,
                rules=mailbox.matter_rules,
            )
            thread = await self._repo.get_or_create_thread(
                tenant_id=mailbox.tenant_id,
                mailbox_id=mailbox.id,
                conversation_id=msg.conversation_id,
                subject=msg.subject,
                matter_ref=matter_ref,
            )
            stored_msg, created = await self._repo.create_message_if_new(
                thread_id=thread.id,
                mailbox_id=mailbox.id,
                external_message_id=msg.external_message_id,
                internet_message_id=msg.internet_message_id,
                sender_email=msg.sender_email,
                body_text=msg.body_text,
                received_at=msg.received_at,
            )
            if not created:
                duplicates_skipped += 1
                continue

            synced_count += 1
            SYNC_MESSAGES_TOTAL.labels(provider=mailbox.provider).inc()
            persisted_atts: list[tuple[Attachment, NormalizedAttachment]] = []
            for att in msg.attachments:
                stored_att, _ = await self._repo.create_attachment_if_new(
                    message_id=stored_msg.id,
                    filename=att.filename,
                    content_type=att.content_type,
                    sha256=att.sha256,
                    size_bytes=att.size_bytes,
                )
                persisted_atts.append((stored_att, att))

            if self._ingest_hook is not None:
                indexed_attachments += await self._ingest_hook(
                    thread, stored_msg, msg, persisted_atts
                )

            if self._webhook_dispatcher is not None:
                for _, raw_att in persisted_atts:
                    dispatched = await self._webhook_dispatcher.dispatch_document_received(
                        tenant_id=mailbox.tenant_id,
                        matter_ref=thread.matter_ref,
                        message_id=stored_msg.id,
                        sender_email=stored_msg.sender_email,
                        attachment=raw_att,
                    )
                    if dispatched:
                        await self._repo.record_audit_event(
                            tenant_id=mailbox.tenant_id,
                            mailbox_id=mailbox.id,
                            event_type="webhook.dispatched",
                            details={
                                "event": "intake.document.received",
                                "filename": raw_att.filename,
                                "sha256": raw_att.sha256,
                            },
                        )

        delta_updated = False
        if batch.next_delta_link and (
            checkpoint is None or batch.next_delta_link != checkpoint.delta_link
        ):
            delta_updated = True
        if batch.highest_imap_uid is not None and (
            checkpoint is None or batch.highest_imap_uid != checkpoint.last_imap_uid
        ):
            delta_updated = True

        # Persist checkpoint only after all messages, attachments, and index nodes succeed.
        await self._repo.update_checkpoint(
            mailbox.id,
            delta_link=batch.next_delta_link,
            last_imap_uid=batch.highest_imap_uid,
        )
        await self._repo.record_audit_event(
            tenant_id=mailbox.tenant_id,
            mailbox_id=mailbox.id,
            event_type="sync.completed",
            details={
                "provider": mailbox.provider,
                "synced_messages": synced_count,
                "duplicates_skipped": duplicates_skipped,
                "indexed_attachments": indexed_attachments,
                "delta_updated": delta_updated,
            },
        )
        await self._session.commit()

        return SyncSummary(
            mailbox_id=mailbox.id,
            synced_messages=synced_count,
            duplicates_skipped=duplicates_skipped,
            indexed_attachments=indexed_attachments,
            delta_updated=delta_updated,
        )
