# GraphIntake RAG — AI Engineering Guide

## Project Overview
GraphIntake RAG is a FastAPI microservice for Microsoft Graph email intake (delta sync + webhook notifications + IMAP fallback), LlamaIndex hybrid/hierarchical RAG over `pgvector`, grounded draft reply synthesis with citations, and HMAC-SHA256 outbound webhooks.

## Architecture Rules
- Maintain clean ports-and-adapters boundaries:
  - `src/graph_intake/api/` — HTTP routers and request/response schemas only.
  - `src/graph_intake/connectors/` — Microsoft Graph (`GraphClient`), IMAP fallback (`ImapClient`), and outbound HMAC webhook dispatcher.
  - `src/graph_intake/db/` — SQLAlchemy 2.x async models, session lifecycle, and idempotent repositories.
  - `src/graph_intake/rag/` — Document extractors (`PDF`, `DOCX`, `EML`, email body), LlamaIndex `SentenceWindowNodeParser` + `PGVectorStore`, and `QueryEngine` / draft synthesis.
  - `src/graph_intake/core/` — Settings, HMAC signing, OpenTelemetry/Prometheus instrumentation.
- Never bypass `tenant_id` metadata filtering in LlamaIndex queries or database queries.
- Never auto-send external emails; only create drafts or return proposed draft replies.

## Verification Commands
- `ruff check src tests mock_graph`
- `mypy --strict src`
- `pytest tests/unit -q`
- `pytest tests/integration -q`
