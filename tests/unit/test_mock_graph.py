"""Unit tests for the local Mock Microsoft Graph server."""

from __future__ import annotations

import base64

from fastapi.testclient import TestClient
from mock_graph.app import app


def test_mock_graph_oauth_delta_attachments_and_drafts() -> None:
    """Verify OAuth2 token, incremental deltaLink cursor, attachments, and createReply."""
    client = TestClient(app)
    assert client.post("/_mock/reset").status_code == 200

    token_resp = client.post("/00000000-0000-0000-0000-000000000001/oauth2/v2.0/token")
    assert token_resp.status_code == 200
    assert token_resp.json()["token_type"] == "Bearer"

    mailbox = "legal@firm.example"
    seed_payload = {
        "mailbox": mailbox,
        "messages": [
            {
                "id": "msg-1",
                "conversation_id": "conv-1",
                "internet_message_id": "<msg-1@firm.example>",
                "subject": "[MATTER-1042] Mutual NDA Redline",
                "sender_email": "counsel@counterparty.example",
                "body_text": "Please review section 4 indemnification cap.",
                "attachments": [
                    {
                        "name": "Mutual_NDA_v3.pdf",
                        "content_type": "application/pdf",
                        "text_content": "Confidentiality term is 3 years.",
                    }
                ],
            }
        ],
    }
    seed_resp = client.post("/_mock/seed", json=seed_payload)
    assert seed_resp.status_code == 200
    assert seed_resp.json()["count"] == 1

    # Initial delta query returns seeded message and a cursor pointing to seq=1.
    delta_1 = client.get(f"/v1.0/users/{mailbox}/mailFolders/inbox/messages/delta")
    assert delta_1.status_code == 200
    body_1 = delta_1.json()
    assert len(body_1["value"]) == 1
    assert body_1["value"][0]["id"] == "msg-1"
    delta_link_1 = body_1["@odata.deltaLink"]
    assert "deltatoken=1" in delta_link_1

    # Re-polling with delta_link_1 yields zero duplicate messages.
    delta_2 = client.get(f"/v1.0/users/{mailbox}/mailFolders/inbox/messages/delta?%24deltatoken=1")
    assert delta_2.status_code == 200
    assert delta_2.json()["value"] == []

    # Seeding a second message returns only the newly added item on next delta poll.
    client.post(
        "/_mock/seed",
        json={
            "mailbox": mailbox,
            "messages": [
                {
                    "id": "msg-2",
                    "subject": "Follow-up on Schedule A",
                    "sender_email": "counsel@counterparty.example",
                    "body_text": "Confirming governing law.",
                }
            ],
        },
    )
    delta_3 = client.get(f"/v1.0/users/{mailbox}/mailFolders/inbox/messages/delta?%24deltatoken=1")
    assert delta_3.status_code == 200
    assert [m["id"] for m in delta_3.json()["value"]] == ["msg-2"]

    # Attachments return base64 contentBytes.
    att_resp = client.get(f"/v1.0/users/{mailbox}/messages/msg-1/attachments")
    assert att_resp.status_code == 200
    atts = att_resp.json()["value"]
    assert len(atts) == 1
    assert atts[0]["name"] == "Mutual_NDA_v3.pdf"
    assert base64.b64decode(atts[0]["contentBytes"]).decode("utf-8") == (
        "Confidentiality term is 3 years."
    )

    # createReply + PATCH persists a draft that can be inspected via /_mock/drafts.
    reply_resp = client.post(
        f"/v1.0/users/{mailbox}/messages/msg-1/createReply",
        json={"comment": "Initial draft"},
    )
    assert reply_resp.status_code == 201
    draft_id = reply_resp.json()["id"]

    patch_resp = client.patch(
        f"/v1.0/users/{mailbox}/messages/{draft_id}",
        json={"body": {"contentType": "Text", "content": "Updated grounded draft reply."}},
    )
    assert patch_resp.status_code == 200

    drafts_resp = client.get("/_mock/drafts")
    assert drafts_resp.status_code == 200
    assert drafts_resp.json()["total"] == 1
    assert drafts_resp.json()["items"][0]["body"]["content"] == "Updated grounded draft reply."
