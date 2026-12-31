"""Pydantic v2 request and response contracts for GraphIntake REST endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Readiness probe payload."""

    status: str
    dependencies: dict[str, str]


class MailboxCreateRequest(BaseModel):
    """Request body for registering an email mailbox."""

    tenant_id: uuid.UUID
    email_address: str
    provider: Literal["msgraph", "imap"] = "msgraph"
    matter_rules: dict[str, Any] | None = None


class MailboxResponse(BaseModel):
    """Registered mailbox response."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    email_address: str
    provider: str
    active: bool


class SyncTriggerRequest(BaseModel):
    """Manual incremental synchronization request."""

    mailbox_id: uuid.UUID


class SyncTriggerResponse(BaseModel):
    """Result metrics from an incremental synchronization pass."""

    mailbox_id: uuid.UUID
    synced_messages: int
    duplicates_skipped: int
    indexed_attachments: int
    delta_updated: bool


class GraphNotificationItem(BaseModel):
    """Single change notification delivered by Microsoft Graph webhooks."""

    subscriptionId: str | None = None
    changeType: str | None = None
    resource: str | None = None
    clientState: str | None = None
    resourceData: dict[str, Any] = Field(default_factory=dict)


class GraphNotificationPayload(BaseModel):
    """Envelope sent by Microsoft Graph to POST /api/v1/webhooks/graph."""

    value: list[GraphNotificationItem] = Field(default_factory=list)


class WebhookAckResponse(BaseModel):
    """Acknowledgement returned for processed Graph webhook notifications."""

    status: str
    synced_mailboxes: int
    synced_messages: int


class ThreadSummary(BaseModel):
    """Thread summary returned by GET /api/v1/threads."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    mailbox_id: uuid.UUID
    conversation_id: str
    matter_ref: str | None
    subject: str
    updated_at: datetime


class ThreadListResponse(BaseModel):
    """Paginated thread listing response."""

    items: list[ThreadSummary]
    total: int


class CitationResponse(BaseModel):
    """Verifiable source citation returned by semantic queries and draft replies."""

    source_type: str
    filename: str
    message_id: str
    snippet: str
    score: float
    page_number: int = 0


class QueryRequest(BaseModel):
    """Tenant-scoped LlamaIndex semantic query request."""

    tenant_id: uuid.UUID
    matter_ref: str | None = None
    query: str
    top_k: int = Field(default=5, ge=1, le=20)


class QueryResponse(BaseModel):
    """Grounded answer with retrieved source citations."""

    answer: str
    citations: list[CitationResponse]


class DraftReplyRequest(BaseModel):
    """Request to synthesize a grounded email reply draft for a thread."""

    instructions: str
    save_to_graph_drafts: bool = True


class DraftReplyResponse(BaseModel):
    """Persisted grounded draft reply with optional Microsoft Graph draft ID."""

    draft_id: uuid.UUID
    external_draft_id: str | None
    body: str
    citations: list[CitationResponse]
