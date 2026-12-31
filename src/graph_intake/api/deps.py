"""FastAPI dependency wiring for connectors and services."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from graph_intake.connectors.graph_client import GraphClient
from graph_intake.connectors.imap_client import ImapClient
from graph_intake.connectors.sync_service import SyncService
from graph_intake.core.config import Settings, get_settings
from graph_intake.db.session import get_db_session


def get_graph_client(settings: Settings = Depends(get_settings)) -> GraphClient:
    """Provide configured Microsoft Graph connector."""
    return GraphClient(settings=settings)


def get_imap_client(settings: Settings = Depends(get_settings)) -> ImapClient:
    """Provide configured IMAP fallback connector."""
    return ImapClient(settings=settings)


def get_sync_service(
    session: AsyncSession = Depends(get_db_session),
    graph_client: GraphClient = Depends(get_graph_client),
    imap_client: ImapClient = Depends(get_imap_client),
) -> SyncService:
    """Assemble SyncService for request-scoped database and connector dependencies."""
    return SyncService(session=session, graph_client=graph_client, imap_client=imap_client)
