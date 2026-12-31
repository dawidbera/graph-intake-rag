# GraphIntake RAG

Production-oriented Python microservice for **Microsoft Graph API** email intake (incremental delta queries, webhook notifications, and IMAP fallback), **LlamaIndex** hierarchical and hybrid RAG over PostgreSQL `pgvector`, grounded draft reply synthesis with verifiable citations, and HMAC-SHA256 outbound webhooks.

Everything runs **100% locally at zero cloud cost** via Docker Compose with PostgreSQL (`pgvector`), Mailpit, and an included Mock Microsoft Graph API server.

---

## System Architecture

```mermaid
flowchart TB
    subgraph External["Email & Workflow Integrations"]
        M365["Microsoft Graph API (or Local Mock Graph)"]
        IMAP["IMAP / SMTP (or Mailpit)"]
        Downstream["Downstream Platform (e.g., LexFlow AI Webhook)"]
    end

    subgraph App["GraphIntake RAG (FastAPI + Python 3.12)"]
        Webhooks["Graph Webhook & Sync API"]
        GraphAdapter["MS Graph / MSAL Client (Delta + Attachments + Drafts)"]
        ImapAdapter["IMAP Fallback Client"]
        Parser["Email & Attachment Extractor (PDF / DOCX / EML / TXT)"]
        Llama["LlamaIndex Pipeline (SentenceWindow + Metadata + QueryEngine)"]
        Dispatcher["HMAC Outbound Webhook Dispatcher"]
        Webhooks --> GraphAdapter
        Webhooks --> ImapAdapter
        GraphAdapter --> Parser
        ImapAdapter --> Parser
        Parser --> Llama
        Parser --> Dispatcher
    end

    subgraph Storage["Persistence"]
        PG[("PostgreSQL 16 + pgvector (Checkpoints, Threads, Vectors)")]
    end

    subgraph Obs["Observability"]
        OTel["OpenTelemetry + Prometheus (/metrics)"]
    end

    M365 <-->|OAuth2 + Delta + Webhooks| GraphAdapter
    IMAP <--> ImapAdapter
    Dispatcher -->|Signed Event| Downstream
    GraphAdapter --> PG
    Llama --> PG
    Webhooks --> PG
    App --> OTel
```

---

## Delta Sync & Grounded Draft Reply Flow

```mermaid
sequenceDiagram
    participant G as MS Graph (or Mock Graph)
    participant API as FastAPI Webhook/Sync
    participant PG as PostgreSQL (Checkpoints + pgvector)
    participant LI as LlamaIndex Engine
    participant W as Downstream Webhook

    G->>API: POST /api/v1/webhooks/graph (notification)
    API->>PG: Load delta_link for mailbox
    API->>G: GET /users/{id}/mailFolders/inbox/messages/delta
    G-->>API: Messages + new @odata.deltaLink
    loop For each new message
        API->>G: GET /messages/{id}/attachments
        G-->>API: PDF / DOCX bytes
        API->>LI: Parse + SentenceWindow chunk + embed
        LI->>PG: Upsert nodes into PGVectorStore (tenant_id metadata)
        API->>PG: Save thread, message, attachment metadata
        API->>W: POST intake.document.received (HMAC-SHA256)
    end
    API->>PG: Commit new delta_link

    Note over API,LI: Attorney requests grounded draft reply
    API->>LI: Query PGVectorStore (filter: tenant_id, thread_id)
    LI-->>API: Draft reply + source citations
    API->>G: POST /messages/{id}/createReply + PATCH (Draft)
    API->>PG: Save draft_replies & audit_events
```

---

## Data Model

```mermaid
erDiagram
    MAILBOXES ||--o{ SYNC_CHECKPOINTS : maintains
    MAILBOXES ||--o{ EMAIL_THREADS : receives
    EMAIL_THREADS ||--o{ EMAIL_MESSAGES : contains
    EMAIL_MESSAGES ||--o{ ATTACHMENTS : includes
    EMAIL_THREADS ||--o{ DRAFT_REPLIES : generates
    MAILBOXES ||--o{ AUDIT_EVENTS : logs

    MAILBOXES {
        uuid id PK
        uuid tenant_id
        string email_address UK
        string provider
        jsonb matter_rules
        string subscription_id
        timestamptz subscription_expires_at
        boolean active
        timestamptz created_at
    }
    SYNC_CHECKPOINTS {
        uuid id PK
        uuid mailbox_id FK
        text delta_link
        bigint last_imap_uid
        timestamptz last_synced_at
    }
    EMAIL_THREADS {
        uuid id PK
        uuid tenant_id
        uuid mailbox_id FK
        string conversation_id
        string matter_ref
        string subject
        timestamptz updated_at
    }
    EMAIL_MESSAGES {
        uuid id PK
        uuid thread_id FK
        uuid mailbox_id FK
        string external_message_id
        string internet_message_id UK
        string sender_email
        text body_text
        timestamptz received_at
    }
    ATTACHMENTS {
        uuid id PK
        uuid message_id FK
        string filename
        string content_type
        string sha256
        int size_bytes
        string index_status
        timestamptz indexed_at
    }
    DRAFT_REPLIES {
        uuid id PK
        uuid thread_id FK
        string external_draft_id
        text draft_body
        jsonb citations
        string status
        timestamptz created_at
    }
    AUDIT_EVENTS {
        uuid id PK
        uuid tenant_id
        uuid mailbox_id FK
        string event_type
        jsonb details
        timestamptz created_at
    }
```

---

## REST API Contracts

| Method | Path | Purpose | Request / Query | Response (`2xx`) |
|---|---|---|---|---|
| `GET` | `/health` | Readiness check (Postgres, Graph/Mock) | — | `200 { status, dependencies: { postgres, graph_api } }` |
| `GET` | `/metrics` | Prometheus runtime metrics | — | `200 text/plain` |
| `POST` | `/api/v1/mailboxes` | Register mailbox for sync | `{ tenant_id, email_address, provider, matter_rules? }` | `201 { id, tenant_id, email_address, provider, active }` |
| `POST` | `/api/v1/sync/trigger` | Trigger incremental delta sync | `{ mailbox_id }` | `200 { mailbox_id, synced_messages, duplicates_skipped, indexed_attachments, delta_updated }` |
| `POST` | `/api/v1/webhooks/graph` | Microsoft Graph validation & notifications | `?validationToken=...` or `{ value: [...] }` | `200 text/plain` or `202 Accepted` |
| `GET` | `/api/v1/threads` | List synced email threads | `?tenant_id=...&matter_ref=...` | `200 { items: [...], total }` |
| `POST` | `/api/v1/query` | LlamaIndex tenant-isolated semantic search | `{ tenant_id, matter_ref?, query, top_k? }` | `200 { answer, citations: [{ source_type, filename, message_id, snippet, score, page_number }] }` |
| `POST` | `/api/v1/threads/{thread_id}/draft-reply` | Generate grounded reply & optional M365 draft | `{ instructions, save_to_graph_drafts }` | `201 { draft_id, external_draft_id?, body, citations }` |

### Outbound Webhook (`intake.document.received`)

Signed with `X-GraphIntake-Signature: sha256=<hmac-sha256>`:

```json
{
  "event": "intake.document.received",
  "tenant_id": "00000000-0000-0000-0000-000000000001",
  "matter_ref": "MATTER-1042",
  "message_id": "8e1c8a92-4a41-4bd8-b2d4-37f4b2d80c11",
  "sender_email": "counsel@counterparty.example",
  "attachment": {
    "filename": "Mutual_NDA_v3.pdf",
    "content_type": "application/pdf",
    "sha256": "..."
  },
  "timestamp": "2026-12-30T23:10:00Z"
}
```

---

## Local Quickstart

```bash
cp .env.example .env
docker compose up -d --build
```

Run the interactive end-to-end demo script:

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python scripts/demo_e2e.py
```

![GraphIntake RAG Demo](docs/assets/demo.gif)

---

## Verification

```bash
.venv/bin/ruff check src tests mock_graph scripts
.venv/bin/ruff format --check src tests mock_graph scripts
.venv/bin/mypy --strict src
.venv/bin/pytest -q
```
