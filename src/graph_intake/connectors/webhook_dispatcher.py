"""Outbound HMAC-SHA256 webhook dispatcher for contract intake events."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

from graph_intake.core.config import Settings
from graph_intake.core.security import sign_webhook_payload
from graph_intake.domain import NormalizedAttachment

_CONTRACT_EXTENSIONS = (".pdf", ".docx")
_CONTRACT_MIME_TYPES = (
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
)


def is_contract_attachment(filename: str, content_type: str) -> bool:
    """Return True when an attachment matches supported contract document formats."""
    lower_name = filename.lower()
    lower_type = content_type.lower()
    return lower_name.endswith(_CONTRACT_EXTENSIONS) or lower_type in _CONTRACT_MIME_TYPES


class OutboundWebhookDispatcher:
    """Dispatches signed 'intake.document.received' events to downstream workflows."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._external_client = http_client

    async def dispatch_document_received(
        self,
        *,
        tenant_id: uuid.UUID,
        matter_ref: str | None,
        message_id: uuid.UUID,
        sender_email: str,
        attachment: NormalizedAttachment,
    ) -> bool:
        """Emit an HMAC-signed intake.document.received webhook if target URL is set."""
        target_url = self._settings.outbound_webhook_url.strip()
        if not target_url or not is_contract_attachment(
            attachment.filename, attachment.content_type
        ):
            return False

        payload: dict[str, Any] = {
            "event": "intake.document.received",
            "tenant_id": str(tenant_id),
            "matter_ref": matter_ref,
            "message_id": str(message_id),
            "sender_email": sender_email,
            "attachment": {
                "filename": attachment.filename,
                "content_type": attachment.content_type,
                "sha256": attachment.sha256,
            },
            "timestamp": datetime.now(UTC).isoformat(),
        }
        raw_body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        signature = sign_webhook_payload(self._settings.outbound_webhook_secret, raw_body)
        headers = {
            "Content-Type": "application/json",
            "X-GraphIntake-Signature": signature,
        }

        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await client.post(target_url, content=raw_body, headers=headers)
            return resp.status_code < 400
        finally:
            if owns_client:
                await client.aclose()
