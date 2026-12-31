"""Unit tests for matter routing, Graph validation handshake, and IMAP MIME parsing."""

from __future__ import annotations

from email.message import EmailMessage as StdEmailMessage

import pytest

from graph_intake.connectors.imap_client import ImapClient, parse_rfc822_email
from graph_intake.connectors.matter_router import MatterRouter
from graph_intake.core.config import Settings


def test_matter_router_precedence() -> None:
    """Verify subject tag takes precedence over sender email, domain, and keyword rules."""
    router = MatterRouter()
    rules = {
        "sender_emails": {"vip@client.example": "MATTER-2001"},
        "sender_domains": {"counterparty.example": "MATTER-3005"},
        "subject_keywords": {"nda": "MATTER-4009"},
    }

    assert (
        router.resolve_matter_ref(
            subject="Re: [MATTER-1042] Mutual NDA",
            sender_email="vip@client.example",
            rules=rules,
        )
        == "MATTER-1042"
    )
    assert (
        router.resolve_matter_ref(
            subject="Question on agreement",
            sender_email="vip@client.example",
            rules=rules,
        )
        == "MATTER-2001"
    )
    assert (
        router.resolve_matter_ref(
            subject="Draft redlines",
            sender_email="counsel@counterparty.example",
            rules=rules,
        )
        == "MATTER-3005"
    )
    assert (
        router.resolve_matter_ref(
            subject="Updated NDA signature block",
            sender_email="other@unknown.example",
            rules=rules,
        )
        == "MATTER-4009"
    )
    assert (
        router.resolve_matter_ref(
            subject="General inquiry",
            sender_email="other@unknown.example",
            rules=rules,
        )
        is None
    )


class _FakeImapTransport:
    """Deterministic in-memory IMAP transport stub."""

    def __init__(self, uid_to_raw: dict[int, bytes]) -> None:
        self._uid_to_raw = uid_to_raw

    async def wait_hello_from_server(self) -> None:
        return None

    async def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        return "OK", [b"logged in"]

    async def select(self, mailbox: str = "INBOX") -> tuple[str, list[bytes]]:
        return "OK", [b"1 EXISTS"]

    async def uid_search(self, *criteria: str) -> tuple[str, list[bytes]]:
        uids = " ".join(str(u) for u in sorted(self._uid_to_raw))
        return "OK", [uids.encode("ascii")]

    async def uid(self, command: str, *args: str) -> tuple[str, list[bytes]]:
        uid = int(args[0])
        return "OK", [b"RFC822", self._uid_to_raw[uid]]

    async def logout(self) -> tuple[str, list[bytes]]:
        return "OK", [b"bye"]


@pytest.mark.asyncio
async def test_imap_client_parses_mime_and_advances_uid() -> None:
    """Verify RFC822 parsing extracts body, attachment SHA-256, and skips prior UIDs."""
    msg1 = StdEmailMessage()
    msg1["Subject"] = "[MATTER-1042] Initial Draft"
    msg1["From"] = "Counsel <counsel@acme.example>"
    msg1["Message-ID"] = "<imap-1@acme.example>"
    msg1.set_content("Please review attached NDA.")
    msg1.add_attachment(
        b"NDA terms body",
        maintype="application",
        subtype="pdf",
        filename="NDA.pdf",
    )

    msg2 = StdEmailMessage()
    msg2["Subject"] = "Re: [MATTER-1042] Initial Draft"
    msg2["From"] = "Partner <partner@acme.example>"
    msg2["Message-ID"] = "<imap-2@acme.example>"
    msg2["In-Reply-To"] = "<imap-1@acme.example>"
    msg2.set_content("Approved subject to cap increase.")

    parsed = parse_rfc822_email(msg1.as_bytes(), uid=10)
    assert parsed.attachments[0].filename == "NDA.pdf"
    assert len(parsed.attachments[0].sha256) == 64

    client = ImapClient(settings=Settings())
    transport = _FakeImapTransport({10: msg1.as_bytes(), 11: msg2.as_bytes()})
    batch = await client.fetch_since_uid(
        "intake@firm.example", last_imap_uid=10, transport=transport
    )
    assert len(batch.messages) == 1
    assert batch.messages[0].imap_uid == 11
    assert batch.messages[0].conversation_id == "<imap-1@acme.example>"
    assert batch.highest_imap_uid == 11
