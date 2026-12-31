"""Reproducible local E2E demo script exercising Mock Graph -> Sync -> LlamaIndex -> Draft."""

from __future__ import annotations

import json
import os
import uuid

import httpx


def main() -> None:
    """Run an end-to-end GraphIntake RAG workflow against local Compose services."""
    api_url = os.getenv("API_URL", "http://localhost:8000")
    mock_graph_url = os.getenv("MOCK_GRAPH_URL", "http://localhost:8090")
    tenant_id = "00000000-0000-0000-0000-000000000001"
    mailbox = "intake@lexfirm.example"

    with (
        httpx.Client(base_url=mock_graph_url, timeout=10.0) as mg,
        httpx.Client(base_url=api_url, timeout=15.0) as api,
    ):
        print("1. Resetting & seeding Mock Microsoft Graph inbox...")
        mg.post("/_mock/reset").raise_for_status()
        mg.post(
            "/_mock/seed",
            json={
                "mailbox": mailbox,
                "messages": [
                    {
                        "id": f"msg-{uuid.uuid4().hex[:8]}",
                        "conversation_id": "conv-nda-2026",
                        "internet_message_id": f"<{uuid.uuid4().hex}@counterparty.example>",
                        "subject": "[MATTER-1042] Mutual NDA v3 Redline",
                        "sender_email": "counsel@counterparty.example",
                        "body_text": (
                            "Please confirm if our 5-year confidentiality survival is acceptable."
                        ),
                        "attachments": [
                            {
                                "name": "Mutual_NDA_v3.pdf",
                                "content_type": "application/pdf",
                                "text_content": (
                                    "Section 6 sets confidentiality survival at 5 years and "
                                    "caps aggregate liability at USD 500,000."
                                ),
                            }
                        ],
                    }
                ],
            },
        ).raise_for_status()

        print("2. Registering mailbox & triggering delta sync...")
        mb = api.post(
            "/api/v1/mailboxes",
            json={"tenant_id": tenant_id, "email_address": mailbox, "provider": "msgraph"},
        )
        mb.raise_for_status()
        mailbox_id = mb.json()["id"]

        sync_res = api.post("/api/v1/sync/trigger", json={"mailbox_id": mailbox_id})
        sync_res.raise_for_status()
        print(json.dumps(sync_res.json(), indent=2))

        print("3. Querying LlamaIndex (tenant-isolated PGVectorStore)...")
        q_res = api.post(
            "/api/v1/query",
            json={
                "tenant_id": tenant_id,
                "matter_ref": "MATTER-1042",
                "query": "What is the confidentiality survival period and liability cap?",
            },
        )
        q_res.raise_for_status()
        print(json.dumps(q_res.json(), indent=2))

        threads = api.get("/api/v1/threads", params={"tenant_id": tenant_id})
        threads.raise_for_status()
        thread_id = threads.json()["items"][0]["id"]

        print("4. Generating grounded draft reply & saving to Graph drafts...")
        draft_res = api.post(
            f"/api/v1/threads/{thread_id}/draft-reply",
            json={
                "instructions": "Accept the 5-year survival period and USD 500,000 cap.",
                "save_to_graph_drafts": True,
            },
        )
        draft_res.raise_for_status()
        print(json.dumps(draft_res.json(), indent=2))


if __name__ == "__main__":
    main()
