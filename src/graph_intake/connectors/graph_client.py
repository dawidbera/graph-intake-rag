"""Microsoft Graph REST client supporting MSAL OAuth2, delta sync, and draft creation."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
import msal
from bs4 import BeautifulSoup

from graph_intake.core.config import Settings
from graph_intake.domain import (
    DeltaSyncBatch,
    NormalizedAttachment,
    NormalizedMessage,
    ProviderSyncError,
)


def _strip_html(raw: str, content_type: str) -> str:
    """Normalize HTML email bodies into readable plain text."""
    if content_type.lower() != "html":
        return raw.strip()
    soup = BeautifulSoup(raw, "html.parser")
    return soup.get_text(separator="\n", strip=True)


def _parse_datetime(value: str | None) -> datetime:
    """Parse ISO-8601 Graph timestamps with Z suffix fallback."""
    if not value:
        return datetime.now(UTC)
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


class GraphClient:
    """Async adapter for Microsoft Graph API (real M365 tenant or local mock-msgraph)."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._external_client = http_client

    async def _acquire_token(self, client: httpx.AsyncClient) -> str:
        """Obtain an OAuth2 bearer token via local token endpoint or MSAL."""
        if self._settings.graph_use_mock_token:
            token_url = (
                f"{self._settings.graph_authority_url.rstrip('/')}"
                f"/{self._settings.graph_tenant_id}/oauth2/v2.0/token"
            )
            resp = await client.post(
                token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._settings.graph_client_id,
                    "client_secret": self._settings.graph_client_secret,
                    "scope": "https://graph.microsoft.com/.default",
                },
            )
            if resp.status_code >= 400:
                raise ProviderSyncError(f"Mock OAuth2 token request failed: {resp.status_code}")
            payload = resp.json()
            return str(payload["access_token"])

        # MSAL ConfidentialClientApplication performs synchronous HTTP internally.
        def _msal_fetch() -> dict[str, Any]:
            authority = (
                f"{self._settings.graph_authority_url.rstrip('/')}/{self._settings.graph_tenant_id}"
            )
            app = msal.ConfidentialClientApplication(
                client_id=self._settings.graph_client_id,
                client_credential=self._settings.graph_client_secret,
                authority=authority,
            )
            result: dict[str, Any] = app.acquire_token_for_client(
                scopes=["https://graph.microsoft.com/.default"]
            )
            return result

        result = await asyncio.to_thread(_msal_fetch)
        access_token = result.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ProviderSyncError(
                f"MSAL token acquisition failed: {result.get('error_description', 'unknown')}"
            )
        return access_token

    async def _with_client(self) -> httpx.AsyncClient:
        """Return injected AsyncClient or instantiate a short-lived one."""
        if self._external_client is not None:
            return self._external_client
        return httpx.AsyncClient(timeout=30.0)

    async def fetch_delta(
        self, mailbox_address: str, delta_link: str | None = None
    ) -> DeltaSyncBatch:
        """Fetch incremental inbox changes and attachment payloads from Microsoft Graph."""
        owns_client = self._external_client is None
        client = await self._with_client()
        try:
            token = await self._acquire_token(client)
            headers = {"Authorization": f"Bearer {token}"}
            encoded_user = quote(mailbox_address, safe="")
            next_url: str | None = (
                delta_link
                if delta_link
                else (
                    f"{self._settings.graph_base_url.rstrip('/')}"
                    f"/users/{encoded_user}/mailFolders/inbox/messages/delta"
                )
            )

            collected: list[NormalizedMessage] = []
            latest_delta_link: str | None = delta_link

            while next_url is not None:
                resp = await client.get(next_url, headers=headers)
                if resp.status_code >= 400:
                    raise ProviderSyncError(
                        f"Graph delta query failed ({resp.status_code}): {resp.text}"
                    )
                data = resp.json()
                for item in data.get("value", []):
                    msg_id = str(item["id"])
                    attachments: list[NormalizedAttachment] = []
                    if item.get("hasAttachments"):
                        attachments = await self._fetch_attachments(
                            client, headers, encoded_user, msg_id
                        )

                    sender_obj = item.get("from", {}).get("emailAddress", {})
                    body_obj = item.get("body", {})
                    body_text = _strip_html(
                        str(body_obj.get("content", "")),
                        str(body_obj.get("contentType", "text")),
                    )
                    collected.append(
                        NormalizedMessage(
                            external_message_id=msg_id,
                            internet_message_id=str(
                                item.get("internetMessageId") or f"<{msg_id}@graph.local>"
                            ),
                            conversation_id=str(item.get("conversationId") or msg_id),
                            subject=str(item.get("subject") or ""),
                            sender_email=str(sender_obj.get("address") or "").lower(),
                            body_text=body_text,
                            received_at=_parse_datetime(item.get("receivedDateTime")),
                            attachments=attachments,
                        )
                    )

                if "@odata.deltaLink" in data:
                    latest_delta_link = str(data["@odata.deltaLink"])
                next_url_raw = data.get("@odata.nextLink")
                next_url = str(next_url_raw) if next_url_raw else None

            return DeltaSyncBatch(messages=collected, next_delta_link=latest_delta_link)
        finally:
            if owns_client:
                await client.aclose()

    async def _fetch_attachments(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        encoded_user: str,
        message_id: str,
    ) -> list[NormalizedAttachment]:
        """Download and hash fileAttachments for a specific message."""
        url = (
            f"{self._settings.graph_base_url.rstrip('/')}"
            f"/users/{encoded_user}/messages/{quote(message_id, safe='')}/attachments"
        )
        resp = await client.get(url, headers=headers)
        if resp.status_code >= 400:
            raise ProviderSyncError(
                f"Graph attachment download failed ({resp.status_code}): {resp.text}"
            )
        attachments: list[NormalizedAttachment] = []
        for raw in resp.json().get("value", []):
            content_b64 = raw.get("contentBytes")
            if not isinstance(content_b64, str):
                # Skip reference/item attachments without inline bytes in MVP.
                continue
            raw_bytes = base64.b64decode(content_b64)
            digest = hashlib.sha256(raw_bytes).hexdigest()
            attachments.append(
                NormalizedAttachment(
                    filename=str(raw.get("name") or "attachment.bin"),
                    content_type=str(raw.get("contentType") or "application/octet-stream"),
                    content_bytes=raw_bytes,
                    sha256=digest,
                    size_bytes=len(raw_bytes),
                )
            )
        return attachments

    async def create_reply_draft(
        self,
        mailbox_address: str,
        reply_to_message_id: str,
        body_text: str,
    ) -> str:
        """Create a draft reply via Microsoft Graph /createReply and update its body."""
        owns_client = self._external_client is None
        client = await self._with_client()
        try:
            token = await self._acquire_token(client)
            headers = {"Authorization": f"Bearer {token}"}
            encoded_user = quote(mailbox_address, safe="")
            encoded_msg = quote(reply_to_message_id, safe="")
            base = self._settings.graph_base_url.rstrip("/")

            create_resp = await client.post(
                f"{base}/users/{encoded_user}/messages/{encoded_msg}/createReply",
                headers=headers,
                json={"comment": ""},
            )
            if create_resp.status_code >= 400:
                raise ProviderSyncError(
                    f"Graph createReply failed ({create_resp.status_code}): {create_resp.text}"
                )
            draft_id = str(create_resp.json()["id"])

            patch_resp = await client.patch(
                f"{base}/users/{encoded_user}/messages/{quote(draft_id, safe='')}",
                headers=headers,
                json={"body": {"contentType": "Text", "content": body_text}},
            )
            if patch_resp.status_code >= 400:
                raise ProviderSyncError(
                    f"Graph draft PATCH failed ({patch_resp.status_code}): {patch_resp.text}"
                )
            return draft_id
        finally:
            if owns_client:
                await client.aclose()
