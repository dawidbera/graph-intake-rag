"""Deterministic matter-matching router for incoming email threads."""

from __future__ import annotations

import re
from typing import Any

# Matches bracketed or plain matter tags such as [MATTER-1042] or MATTER-9001.
_MATTER_TAG_RE = re.compile(r"\b(MATTER-\d+)\b", re.IGNORECASE)


class MatterRouter:
    """Resolves a client matter reference from subject tags and mailbox routing rules."""

    def resolve_matter_ref(
        self,
        *,
        subject: str,
        sender_email: str,
        rules: dict[str, Any] | None = None,
    ) -> str | None:
        """Determine matter_ref using precedence: subject tag > sender email > domain > keyword."""
        tag_match = _MATTER_TAG_RE.search(subject)
        if tag_match is not None:
            return tag_match.group(1).upper()

        if not rules:
            return None

        normalized_sender = sender_email.strip().lower()
        sender_emails = rules.get("sender_emails")
        if isinstance(sender_emails, dict):
            matched = sender_emails.get(normalized_sender)
            if isinstance(matched, str) and matched.strip():
                return matched.strip().upper()

        if "@" in normalized_sender:
            domain = normalized_sender.split("@", 1)[1]
            sender_domains = rules.get("sender_domains")
            if isinstance(sender_domains, dict):
                matched_domain = sender_domains.get(domain)
                if isinstance(matched_domain, str) and matched_domain.strip():
                    return matched_domain.strip().upper()

        lowered_subject = subject.lower()
        subject_keywords = rules.get("subject_keywords")
        if isinstance(subject_keywords, dict):
            for keyword, matter_ref in subject_keywords.items():
                if (
                    isinstance(keyword, str)
                    and isinstance(matter_ref, str)
                    and keyword.lower() in lowered_subject
                ):
                    return matter_ref.strip().upper()

        return None
