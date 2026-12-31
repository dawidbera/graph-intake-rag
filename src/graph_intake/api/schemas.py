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
