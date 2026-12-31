"""IMAP fallback connector for standard mailboxes when Microsoft Graph is unavailable."""

from __future__ import annotations

import contextlib
import email
import hashlib
from datetime import UTC, datetime
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from typing import Protocol

import aioimaplib
from bs4 import BeautifulSoup

from graph_intake.core.config import Settings
from graph_intake.domain import (
    DeltaSyncBatch,
    NormalizedAttachment,
    NormalizedMessage,
    ProviderSyncError,
)


class ImapTransport(Protocol):
    """Minimal async IMAP protocol surface allowing deterministic testing."""

    async def wait_hello_from_server(self) -> None: ...
    async def login(self, user: str, password: str) -> tuple[str, list[bytes]]: ...
    async def select(self, mailbox: str = "INBOX") -> tuple[str, list[bytes]]: ...
    async def uid_search(self, *criteria: str) -> tuple[str, list[bytes]]: ...
    async def uid(self, command: str, *args: str) -> tuple[str, list[bytes]]: ...
    async def logout(self) -> tuple[str, list[bytes]]: ...


def parse_rfc822_email(raw_bytes: bytes, uid: int) -> NormalizedMessage:
    """Parse an RFC822 MIME message into a NormalizedMessage with SHA-256 attachments."""
    parsed: Message = email.message_from_bytes(raw_bytes)
    subject = str(parsed.get("Subject", "") or "")
    internet_id = str(parsed.get("Message-ID") or f"<imap-uid-{uid}@imap.local>").strip()
    in_reply_to = str(parsed.get("In-Reply-To") or "").strip()
    references = str(parsed.get("References") or "").strip()
    # Group replies with their root conversation using References/In-Reply-To when available.
    conversation_id = (references.split()[0] if references else in_reply_to) or internet_id

    _, sender_addr = parseaddr(str(parsed.get("From", "")))
    date_header = parsed.get("Date")
    received_at = datetime.now(UTC)
    if isinstance(date_header, str) and date_header:
        try:
            dt = parsedate_to_datetime(date_header)
            received_at = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except (TypeError, ValueError):
            received_at = datetime.now(UTC)

    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[NormalizedAttachment] = []

    if parsed.is_multipart():
        for part in parsed.walk():
            disposition = str(part.get("Content-Disposition") or "").lower()
            filename = part.get_filename()
            content_type = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue
            if filename or "attachment" in disposition:
                digest = hashlib.sha256(payload).hexdigest()
                attachments.append(
                    NormalizedAttachment(
                        filename=filename or "attachment.bin",
                        content_type=content_type,
                        content_bytes=payload,
                        sha256=digest,
                        size_bytes=len(payload),
                    )
                )
            elif content_type == "text/plain":
                plain_parts.append(payload.decode("utf-8", errors="replace"))
            elif content_type == "text/html":
                html_parts.append(payload.decode("utf-8", errors="replace"))
    else:
        payload = parsed.get_payload(decode=True)
        if isinstance(payload, bytes):
            text = payload.decode("utf-8", errors="replace")
            if parsed.get_content_type() == "text/html":
                html_parts.append(text)
            else:
                plain_parts.append(text)

    if plain_parts:
        body_text = "\n".join(plain_parts).strip()
    elif html_parts:
        soup = BeautifulSoup("\n".join(html_parts), "html.parser")
        body_text = soup.get_text(separator="\n", strip=True)
    else:
        body_text = ""

    return NormalizedMessage(
        external_message_id=f"imap-{uid}",
        internet_message_id=internet_id,
        conversation_id=conversation_id,
        subject=subject,
        sender_email=sender_addr.lower(),
        body_text=body_text,
        received_at=received_at,
        attachments=attachments,
        imap_uid=uid,
    )


class ImapClient:
    """Async IMAP fallback connector using UID checkpoints."""

    def __init__(self, settings: Settings, username: str = "", password: str = "") -> None:
        self._settings = settings
        self._username = username
        self._password = password

    def _create_transport(self) -> ImapTransport:
        """Instantiate an aioimaplib IMAP4 or IMAP4_SSL client."""
        if self._settings.imap_use_ssl:
            client = aioimaplib.IMAP4_SSL(
                host=self._settings.imap_host, port=self._settings.imap_port
            )
            return client  # type: ignore[no-any-return]
        client = aioimaplib.IMAP4(host=self._settings.imap_host, port=self._settings.imap_port)
        return client  # type: ignore[no-any-return]

    async def fetch_since_uid(
        self,
        mailbox_address: str,
        last_imap_uid: int | None = None,
        transport: ImapTransport | None = None,
    ) -> DeltaSyncBatch:
        """Fetch RFC822 messages whose IMAP UID is strictly greater than last_imap_uid."""
        client = transport or self._create_transport()
        try:
            await client.wait_hello_from_server()
            login_user = self._username or mailbox_address
            status, _ = await client.login(login_user, self._password)
            if status != "OK":
                raise ProviderSyncError(f"IMAP login failed for {login_user}")
            await client.select("INBOX")

            criteria = f"UID {last_imap_uid + 1}:*" if last_imap_uid else "ALL"
            search_status, data = await client.uid_search(criteria)
            if search_status != "OK":
                raise ProviderSyncError("IMAP UID search failed")

            raw_uids = data[0].decode("utf-8", errors="ignore").split() if data else []
            uids = [int(u) for u in raw_uids if u.isdigit()]
            if last_imap_uid is not None:
                # IMAP UID range N:* still includes max UID when N > max UID.
                uids = [u for u in uids if u > last_imap_uid]

            messages: list[NormalizedMessage] = []
            highest_uid = last_imap_uid
            for uid in sorted(uids):
                fetch_status, fetch_data = await client.uid("fetch", str(uid), "(RFC822)")
                if fetch_status != "OK" or len(fetch_data) < 2:
                    continue
                raw_payload = fetch_data[1]
                if isinstance(raw_payload, (bytes, bytearray)):
                    messages.append(parse_rfc822_email(bytes(raw_payload), uid))
                    highest_uid = max(highest_uid or 0, uid)

            return DeltaSyncBatch(messages=messages, highest_imap_uid=highest_uid)
        finally:
            with contextlib.suppress(Exception):
                await client.logout()
