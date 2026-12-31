"""FastAPI dependency wiring for connectors, repositories, and LlamaIndex RAG services."""

from __future__ import annotations

from functools import lru_cache

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from graph_intake.connectors.graph_client import GraphClient
from graph_intake.connectors.imap_client import ImapClient
from graph_intake.connectors.sync_service import SyncService
from graph_intake.connectors.webhook_dispatcher import OutboundWebhookDispatcher
from graph_intake.core.config import Settings, get_settings
from graph_intake.db.models import Attachment, EmailMessage, EmailThread
from graph_intake.db.repositories import IntakeRepository
from graph_intake.db.session import get_db_session
from graph_intake.domain import NormalizedAttachment, NormalizedMessage
from graph_intake.rag.embeddings import build_embed_model
from graph_intake.rag.ingestion import LlamaIndexIngestionPipeline
from graph_intake.rag.query_engine import GroundedQueryEngine, build_llm
from graph_intake.rag.vector_store import build_pg_vector_store


@lru_cache(maxsize=1)
def get_ingestion_pipeline() -> LlamaIndexIngestionPipeline:
    """Return cached LlamaIndex ingestion pipeline sharing PGVectorStore connection pools."""
    settings = get_settings()
    return LlamaIndexIngestionPipeline(
        vector_store=build_pg_vector_store(settings),
        embed_model=build_embed_model(settings),
    )


@lru_cache(maxsize=1)
def get_query_engine() -> GroundedQueryEngine:
    """Return cached GroundedQueryEngine sharing PGVectorStore and configured LLM."""
    settings = get_settings()
    return GroundedQueryEngine(
        vector_store=build_pg_vector_store(settings),
        embed_model=build_embed_model(settings),
        llm=build_llm(settings),
    )


def get_graph_client(settings: Settings = Depends(get_settings)) -> GraphClient:
    """Provide configured Microsoft Graph connector."""
    return GraphClient(settings=settings)


def get_imap_client(settings: Settings = Depends(get_settings)) -> ImapClient:
    """Provide configured IMAP fallback connector."""
    return ImapClient(settings=settings)


def get_webhook_dispatcher(
    settings: Settings = Depends(get_settings),
) -> OutboundWebhookDispatcher:
    """Provide outbound HMAC-SHA256 webhook dispatcher."""
    return OutboundWebhookDispatcher(settings=settings)


def get_sync_service(
    session: AsyncSession = Depends(get_db_session),
    graph_client: GraphClient = Depends(get_graph_client),
    imap_client: ImapClient = Depends(get_imap_client),
    pipeline: LlamaIndexIngestionPipeline = Depends(get_ingestion_pipeline),
    dispatcher: OutboundWebhookDispatcher = Depends(get_webhook_dispatcher),
) -> SyncService:
    """Assemble SyncService wired to LlamaIndex ingestion and webhook dispatch."""
    repo = IntakeRepository(session)

    async def _ingest_hook(
        thread: EmailThread,
        stored_message: EmailMessage,
        normalized_message: NormalizedMessage,
        attachments: list[tuple[Attachment, NormalizedAttachment]],
    ) -> int:
        return await pipeline.ingest_message(
            repo=repo,
            thread=thread,
            stored_message=stored_message,
            normalized_message=normalized_message,
            attachments=attachments,
        )

    return SyncService(
        session=session,
        graph_client=graph_client,
        imap_client=imap_client,
        ingest_hook=_ingest_hook,
        webhook_dispatcher=dispatcher,
    )
