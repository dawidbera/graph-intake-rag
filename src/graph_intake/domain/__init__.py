"""Domain data transfer objects and explicit application exceptions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime


class GraphIntakeError(Exception):
    """Base exception for domain and integration failures."""


class MailboxNotFoundError(GraphIntakeError):
    """Raised when a target mailbox does not exist."""


class ThreadNotFoundError(GraphIntakeError):
    """Raised when a target email thread does not exist."""


class TenantIsolationError(GraphIntakeError):
    """Raised when an operation attempts cross-tenant data access."""


class ProviderSyncError(GraphIntakeError):
    """Raised when Microsoft Graph or IMAP synchronization fails."""


@dataclass(frozen=True)
class NormalizedAttachment:
    """Provider-agnostic attachment payload ready for persistence and RAG extraction."""

    filename: str
    content_type: str
    content_bytes: bytes
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class NormalizedMessage:
    """Provider-agnostic normalized email message."""

    external_message_id: str
    internet_message_id: str
    conversation_id: str
    subject: str
    sender_email: str
    body_text: str
    received_at: datetime
    attachments: list[NormalizedAttachment] = field(default_factory=list)
    imap_uid: int | None = None


@dataclass(frozen=True)
class DeltaSyncBatch:
    """Incremental synchronization batch from Microsoft Graph or IMAP."""

    messages: list[NormalizedMessage]
    next_delta_link: str | None = None
    highest_imap_uid: int | None = None


@dataclass(frozen=True)
class SyncSummary:
    """Result summary returned by synchronization triggers and webhook handlers."""

    mailbox_id: uuid.UUID
    synced_messages: int
    duplicates_skipped: int
    indexed_attachments: int
    delta_updated: bool
