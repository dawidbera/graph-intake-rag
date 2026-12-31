"""Lightweight Microsoft Graph API and OAuth2 emulator for local development and CI."""

from __future__ import annotations

import base64
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field


class SeedAttachment(BaseModel):
    """Attachment payload accepted by the mock Graph seed endpoint."""

    name: str
    content_type: str = "application/pdf"
    content_base64: str | None = None
    text_content: str | None = None


class SeedMessage(BaseModel):
    """Incoming email message payload accepted by the mock Graph seed endpoint."""

    id: str | None = None
    conversation_id: str | None = None
    internet_message_id: str | None = None
    subject: str
    sender_email: str
    body_text: str
    received_at: str | None = None
    attachments: list[SeedAttachment] = Field(default_factory=list)


class SeedRequest(BaseModel):
    """Batch seed request targeting a specific mailbox address."""

    mailbox: str
    messages: list[SeedMessage]


class CreateReplyRequest(BaseModel):
    """Microsoft Graph createReply request body subset."""

    comment: str | None = None
    message: dict[str, Any] | None = None


class PatchMessageRequest(BaseModel):
    """Microsoft Graph PATCH message request body subset."""

    subject: str | None = None
    body: dict[str, str] | None = None


@dataclass
class StoredAttachment:
    """In-memory representation of a Graph fileAttachment."""

    id: str
    name: str
    content_type: str
    content_base64: str
    size: int


@dataclass
class StoredMessage:
    """In-memory representation of a Graph email message."""

    seq: int
    id: str
    mailbox: str
    conversation_id: str
    internet_message_id: str
    subject: str
    sender_email: str
    body_text: str
    received_at: str
    attachments: list[StoredAttachment] = field(default_factory=list)


@dataclass
class StoredDraft:
    """In-memory representation of a created Graph draft reply."""

    id: str
    mailbox: str
    reply_to_message_id: str
    conversation_id: str
    subject: str
    body_content: str
    body_content_type: str
    created_at: str


class MockGraphStore:
    """Thread-safe-in-async-loop state container for mocked mailboxes and drafts."""

    def __init__(self) -> None:
        self.mailboxes: dict[str, list[StoredMessage]] = {}
        self.messages_by_id: dict[str, StoredMessage] = {}
        self.drafts: dict[str, StoredDraft] = {}

    def reset(self) -> None:
        """Clear all seeded messages and generated drafts."""
        self.mailboxes.clear()
        self.messages_by_id.clear()
        self.drafts.clear()

    def seed_messages(self, mailbox: str, messages: list[SeedMessage]) -> list[str]:
        """Append messages to a mailbox in arrival order for delta cursor tracking."""
        normalized = mailbox.lower()
        bucket = self.mailboxes.setdefault(normalized, [])
        created_ids: list[str] = []

        for item in messages:
            msg_id = item.id or f"msg-{uuid.uuid4().hex[:12]}"
            conv_id = item.conversation_id or f"conv-{uuid.uuid4().hex[:10]}"
            internet_id = item.internet_message_id or f"<{msg_id}@mock.graph.local>"
            received_at = item.received_at or datetime.now(UTC).isoformat()

            stored_attachments: list[StoredAttachment] = []
            for att in item.attachments:
                if att.content_base64 is not None:
                    raw_bytes = base64.b64decode(att.content_base64)
                    encoded = att.content_base64
                else:
                    raw_bytes = (att.text_content or "").encode("utf-8")
                    encoded = base64.b64encode(raw_bytes).decode("ascii")
                stored_attachments.append(
                    StoredAttachment(
                        id=f"att-{uuid.uuid4().hex[:12]}",
                        name=att.name,
                        content_type=att.content_type,
                        content_base64=encoded,
                        size=len(raw_bytes),
                    )
                )

            stored = StoredMessage(
                seq=len(bucket) + 1,
                id=msg_id,
                mailbox=normalized,
                conversation_id=conv_id,
                internet_message_id=internet_id,
                subject=item.subject,
                sender_email=item.sender_email,
                body_text=item.body_text,
                received_at=received_at,
                attachments=stored_attachments,
            )
            bucket.append(stored)
            self.messages_by_id[msg_id] = stored
            created_ids.append(msg_id)

        return created_ids


store = MockGraphStore()
app = FastAPI(title="Mock Microsoft Graph API", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    """Readiness probe for Docker Compose and integration tests."""
    return {"status": "ok", "service": "mock-msgraph"}


@app.post("/oauth2/v2.0/token")
@app.post("/{tenant_id}/oauth2/v2.0/token")
def issue_token(tenant_id: str = "common") -> dict[str, Any]:
    """Return a deterministic OAuth2 bearer token payload without external Azure calls."""
    return {
        "token_type": "Bearer",
        "expires_in": 3600,
        "ext_expires_in": 3600,
        "access_token": f"mock-graph-token-{tenant_id}",
    }


@app.post("/_mock/reset")
def reset_store() -> dict[str, str]:
    """Reset all mocked mailboxes and drafts between test runs."""
    store.reset()
    return {"status": "reset"}


@app.post("/_mock/seed")
def seed_mailbox(payload: SeedRequest) -> dict[str, Any]:
    """Seed one or more email messages with optional attachments into a mailbox."""
    ids = store.seed_messages(payload.mailbox, payload.messages)
    return {"mailbox": payload.mailbox.lower(), "seeded_ids": ids, "count": len(ids)}


@app.get("/_mock/drafts")
def list_drafts() -> dict[str, Any]:
    """Inspect drafts created via Microsoft Graph createReply/PATCH calls."""
    items = [
        {
            "id": d.id,
            "mailbox": d.mailbox,
            "reply_to_message_id": d.reply_to_message_id,
            "conversation_id": d.conversation_id,
            "subject": d.subject,
            "body": {"contentType": d.body_content_type, "content": d.body_content},
            "created_at": d.created_at,
        }
        for d in store.drafts.values()
    ]
    return {"items": items, "total": len(items)}


@app.get("/v1.0/users/{user_id}/mailFolders/inbox/messages/delta")
def get_inbox_delta(
    user_id: str,
    request: Request,
    deltatoken: str | None = Query(default=None, alias="$deltatoken"),
) -> dict[str, Any]:
    """Return messages added since the supplied $deltatoken cursor and a new deltaLink."""
    mailbox = user_id.lower()
    messages = store.mailboxes.get(mailbox, [])
    # Cursor tracks the highest 1-based sequence number already synchronized.
    cursor = 0
    if deltatoken is not None:
        try:
            cursor = max(0, int(deltatoken))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid $deltatoken") from exc

    delta_items = [m for m in messages if m.seq > cursor]
    new_cursor = messages[-1].seq if messages else cursor

    base = str(request.base_url).rstrip("/")
    delta_link = (
        f"{base}/v1.0/users/{user_id}/mailFolders/inbox/messages/delta?%24deltatoken={new_cursor}"
    )

    return {
        "@odata.context": f"{base}/v1.0/$metadata#Collection(message)",
        "@odata.deltaLink": delta_link,
        "value": [
            {
                "id": m.id,
                "conversationId": m.conversation_id,
                "internetMessageId": m.internet_message_id,
                "subject": m.subject,
                "receivedDateTime": m.received_at,
                "from": {"emailAddress": {"address": m.sender_email}},
                "body": {"contentType": "text", "content": m.body_text},
                "hasAttachments": len(m.attachments) > 0,
            }
            for m in delta_items
        ],
    }


@app.get("/v1.0/users/{user_id}/messages/{message_id}/attachments")
def get_message_attachments(user_id: str, message_id: str) -> dict[str, Any]:
    """Return Graph fileAttachment objects with base64-encoded contentBytes."""
    message = store.messages_by_id.get(message_id)
    if message is None or message.mailbox != user_id.lower():
        raise HTTPException(status_code=404, detail="Message not found")

    return {
        "value": [
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "id": att.id,
                "name": att.name,
                "contentType": att.content_type,
                "size": att.size,
                "contentBytes": att.content_base64,
            }
            for att in message.attachments
        ]
    }


@app.post("/v1.0/users/{user_id}/messages/{message_id}/createReply", status_code=201)
def create_reply_draft(
    user_id: str,
    message_id: str,
    payload: CreateReplyRequest | None = None,
) -> dict[str, Any]:
    """Create a draft reply in the mailbox matching Microsoft Graph /createReply semantics."""
    message = store.messages_by_id.get(message_id)
    if message is None or message.mailbox != user_id.lower():
        raise HTTPException(status_code=404, detail="Message not found")

    draft_id = f"draft-{uuid.uuid4().hex[:12]}"
    body_content = ""
    body_type = "Text"
    if payload is not None:
        if payload.message and isinstance(payload.message.get("body"), dict):
            body_dict = payload.message["body"]
            body_content = str(body_dict.get("content", ""))
            body_type = str(body_dict.get("contentType", "Text"))
        elif payload.comment:
            body_content = payload.comment

    draft = StoredDraft(
        id=draft_id,
        mailbox=user_id.lower(),
        reply_to_message_id=message.id,
        conversation_id=message.conversation_id,
        subject=f"Re: {message.subject}",
        body_content=body_content,
        body_content_type=body_type,
        created_at=datetime.now(UTC).isoformat(),
    )
    store.drafts[draft_id] = draft

    return {
        "id": draft.id,
        "conversationId": draft.conversation_id,
        "subject": draft.subject,
        "isDraft": True,
        "body": {"contentType": draft.body_content_type, "content": draft.body_content},
    }


@app.patch("/v1.0/users/{user_id}/messages/{draft_id}")
def patch_draft_message(
    user_id: str,
    draft_id: str,
    payload: PatchMessageRequest,
) -> dict[str, Any]:
    """Update a created draft message body or subject."""
    draft = store.drafts.get(draft_id)
    if draft is None or draft.mailbox != user_id.lower():
        raise HTTPException(status_code=404, detail="Draft not found")

    if payload.subject is not None:
        draft.subject = payload.subject
    if payload.body is not None:
        if "content" in payload.body:
            draft.body_content = payload.body["content"]
        if "contentType" in payload.body:
            draft.body_content_type = payload.body["contentType"]

    return {
        "id": draft.id,
        "conversationId": draft.conversation_id,
        "subject": draft.subject,
        "isDraft": True,
        "body": {"contentType": draft.body_content_type, "content": draft.body_content},
    }
