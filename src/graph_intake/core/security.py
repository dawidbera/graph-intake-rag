"""HMAC-SHA256 payload signing and verification for outbound intake webhooks."""

from __future__ import annotations

import hashlib
import hmac


def sign_webhook_payload(secret: str, body: bytes) -> str:
    """Compute an X-GraphIntake-Signature header value ('sha256=<hex>')."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(secret: str, body: bytes, signature: str) -> bool:
    """Verify an incoming X-GraphIntake-Signature using constant-time comparison."""
    expected = sign_webhook_payload(secret, body)
    return hmac.compare_digest(expected, signature)
