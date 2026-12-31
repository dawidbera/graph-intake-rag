"""Unit tests for SQLAlchemy model metadata and table constraints."""

from __future__ import annotations

from graph_intake.db.models import Base


def test_metadata_contains_expected_tables() -> None:
    """Verify all seven required relational tables are registered on Base.metadata."""
    expected = {
        "mailboxes",
        "sync_checkpoints",
        "email_threads",
        "email_messages",
        "attachments",
        "draft_replies",
        "audit_events",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))
