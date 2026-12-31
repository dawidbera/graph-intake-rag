"""SQLAlchemy 2.x ORM models for mailboxes, checkpoints, email threads, and audit logs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp for database defaults."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base shared by all GraphIntake ORM entities."""


class Mailbox(Base):
    """Registered email account synchronized via Microsoft Graph or IMAP."""

    __tablename__ = "mailboxes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    email_address: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="msgraph")
    matter_rules: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    subscription_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subscription_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    checkpoint: Mapped[SyncCheckpoint | None] = relationship(
        back_populates="mailbox", uselist=False, cascade="all, delete-orphan"
    )
    threads: Mapped[list[EmailThread]] = relationship(
        back_populates="mailbox", cascade="all, delete-orphan"
    )


class SyncCheckpoint(Base):
    """Incremental synchronization cursor preserving Graph deltaLink and IMAP UID."""

    __tablename__ = "sync_checkpoints"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("mailboxes.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    delta_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_imap_uid: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    mailbox: Mapped[Mailbox] = relationship(back_populates="checkpoint")


class EmailThread(Base):
    """Conversation thread grouped by provider conversation_id within a mailbox."""

    __tablename__ = "email_threads"
    __table_args__ = (
        UniqueConstraint("mailbox_id", "conversation_id", name="uq_thread_mailbox_conversation"),
        Index("ix_email_threads_tenant_matter", "tenant_id", "matter_ref"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("mailboxes.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[str] = mapped_column(String(255), nullable=False)
    matter_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    subject: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    mailbox: Mapped[Mailbox] = relationship(back_populates="threads")
    messages: Mapped[list[EmailMessage]] = relationship(
        back_populates="thread", cascade="all, delete-orphan"
    )
    draft_replies: Mapped[list[DraftReply]] = relationship(
        back_populates="thread", cascade="all, delete-orphan"
    )


class EmailMessage(Base):
    """Individual email message deduplicated by (mailbox_id, internet_message_id)."""

    __tablename__ = "email_messages"
    __table_args__ = (
        UniqueConstraint(
            "mailbox_id", "internet_message_id", name="uq_message_mailbox_internet_id"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    thread_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("email_threads.id", ondelete="CASCADE"), nullable=False
    )
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("mailboxes.id", ondelete="CASCADE"), nullable=False
    )
    external_message_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    internet_message_id: Mapped[str] = mapped_column(String(512), nullable=False)
    sender_email: Mapped[str] = mapped_column(String(320), nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    thread: Mapped[EmailThread] = relationship(back_populates="messages")
    attachments: Mapped[list[Attachment]] = relationship(
        back_populates="message", cascade="all, delete-orphan"
    )


class Attachment(Base):
    """File attachment metadata and LlamaIndex indexing status."""

    __tablename__ = "attachments"
    __table_args__ = (
        UniqueConstraint("message_id", "sha256", "filename", name="uq_attachment_msg_sha_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("email_messages.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    index_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    message: Mapped[EmailMessage] = relationship(back_populates="attachments")


class DraftReply(Base):
    """Grounded email draft reply with structured source citations."""

    __tablename__ = "draft_replies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    thread_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("email_threads.id", ondelete="CASCADE"), nullable=False
    )
    external_draft_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    draft_body: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="generated")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    thread: Mapped[EmailThread] = relationship(back_populates="draft_replies")


class AuditEvent(Base):
    """Immutable audit trail for sync runs, draft creation, and webhook dispatches."""

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    mailbox_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("mailboxes.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
