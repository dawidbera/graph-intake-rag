"""Core REST endpoints for health, mailboxes, delta sync, webhooks, and threads."""

from __future__ import annotations

import re
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from graph_intake.api.deps import get_sync_service
from graph_intake.api.schemas import (
    GraphNotificationPayload,
    HealthResponse,
    MailboxCreateRequest,
    MailboxResponse,
    SyncTriggerRequest,
    SyncTriggerResponse,
    ThreadListResponse,
    ThreadSummary,
    WebhookAckResponse,
)
from graph_intake.connectors.sync_service import SyncService
from graph_intake.core.config import Settings, get_settings
from graph_intake.db.models import Mailbox
from graph_intake.db.repositories import IntakeRepository
from graph_intake.db.session import get_db_session
from graph_intake.domain import MailboxNotFoundError, ProviderSyncError

router = APIRouter()

_RESOURCE_USER_RE = re.compile(r"users/([^/]+)", re.IGNORECASE)


@router.get("/health", response_model=HealthResponse)
async def health_check(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    """Check PostgreSQL connectivity and Graph/Mock endpoint reachability."""
    pg_status = "ok"
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        pg_status = "error"

    graph_status = "ok"
    if settings.graph_use_mock_token:
        health_url = f"{settings.graph_authority_url.rstrip('/')}/health"
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(health_url)
                if resp.status_code >= 500:
                    graph_status = "degraded"
        except Exception:
            graph_status = "unreachable"

    overall = "ok" if pg_status == "ok" else "degraded"
    return HealthResponse(
        status=overall,
        dependencies={"postgres": pg_status, "graph_api": graph_status},
    )


@router.post(
    "/api/v1/mailboxes",
    response_model=MailboxResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register_mailbox(
    payload: MailboxCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> MailboxResponse:
    """Register or update a mailbox for incremental synchronization."""
    repo = IntakeRepository(session)
    mailbox = await repo.register_mailbox(
        tenant_id=payload.tenant_id,
        email_address=payload.email_address,
        provider=payload.provider,
        matter_rules=payload.matter_rules,
    )
    await session.commit()
    return MailboxResponse(
        id=mailbox.id,
        tenant_id=mailbox.tenant_id,
        email_address=mailbox.email_address,
        provider=mailbox.provider,
        active=mailbox.active,
    )


@router.post("/api/v1/sync/trigger", response_model=SyncTriggerResponse)
async def trigger_sync(
    payload: SyncTriggerRequest,
    sync_service: SyncService = Depends(get_sync_service),
) -> SyncTriggerResponse:
    """Trigger an incremental synchronization run for a registered mailbox."""
    try:
        summary = await sync_service.sync_mailbox(payload.mailbox_id)
    except MailboxNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProviderSyncError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return SyncTriggerResponse(
        mailbox_id=summary.mailbox_id,
        synced_messages=summary.synced_messages,
        duplicates_skipped=summary.duplicates_skipped,
        indexed_attachments=summary.indexed_attachments,
        delta_updated=summary.delta_updated,
    )


@router.post("/api/v1/webhooks/graph")
async def graph_webhook(
    validationToken: str | None = Query(default=None),
    payload: GraphNotificationPayload | None = None,
    session: AsyncSession = Depends(get_db_session),
    sync_service: SyncService = Depends(get_sync_service),
) -> Response:
    """Handle Microsoft Graph subscription validation handshakes and change notifications."""
    if validationToken is not None:
        # Graph subscription setup requires exact plain-text reflection of validationToken.
        return PlainTextResponse(content=validationToken, status_code=status.HTTP_200_OK)

    target_mailbox_ids: set[uuid.UUID] = set()
    repo = IntakeRepository(session)
    if payload is not None:
        for item in payload.value:
            if item.subscriptionId:
                sub_mailbox = await session.scalar(
                    select(Mailbox).where(Mailbox.subscription_id == item.subscriptionId)
                )
                if sub_mailbox is not None:
                    target_mailbox_ids.add(sub_mailbox.id)
                    continue
            if item.resource:
                match = _RESOURCE_USER_RE.search(item.resource)
                if match is not None:
                    mailbox = await repo.get_mailbox_by_email(match.group(1))
                    if mailbox is not None:
                        target_mailbox_ids.add(mailbox.id)

    synced_messages = 0
    for mailbox_id in target_mailbox_ids:
        summary = await sync_service.sync_mailbox(mailbox_id)
        synced_messages += summary.synced_messages

    ack = WebhookAckResponse(
        status="accepted",
        synced_mailboxes=len(target_mailbox_ids),
        synced_messages=synced_messages,
    )
    return Response(
        content=ack.model_dump_json(),
        media_type="application/json",
        status_code=status.HTTP_202_ACCEPTED,
    )


@router.get("/api/v1/threads", response_model=ThreadListResponse)
async def list_threads(
    tenant_id: uuid.UUID = Query(...),
    matter_ref: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> ThreadListResponse:
    """List synchronized email threads scoped strictly to tenant_id."""
    repo = IntakeRepository(session)
    threads, total = await repo.list_threads(
        tenant_id=tenant_id,
        matter_ref=matter_ref,
        limit=limit,
        offset=offset,
    )
    return ThreadListResponse(
        items=[
            ThreadSummary(
                id=t.id,
                tenant_id=t.tenant_id,
                mailbox_id=t.mailbox_id,
                conversation_id=t.conversation_id,
                matter_ref=t.matter_ref,
                subject=t.subject,
                updated_at=t.updated_at,
            )
            for t in threads
        ],
        total=total,
    )
