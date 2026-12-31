"""Shared pytest fixtures ensuring async DB and vector-store pools reset per test loop."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from graph_intake.api.deps import get_ingestion_pipeline, get_query_engine
from graph_intake.db.session import get_engine, get_session_factory


@pytest.fixture(autouse=True)
async def reset_async_pools() -> AsyncIterator[None]:
    """Dispose cached asyncpg engines after each test so function-scoped loops stay isolated."""
    yield

    if get_ingestion_pipeline.cache_info().currsize > 0:
        pipeline = get_ingestion_pipeline()
        await pipeline._vector_store.close()
        get_ingestion_pipeline.cache_clear()

    if get_query_engine.cache_info().currsize > 0:
        query_engine = get_query_engine()
        await query_engine._vector_store.close()
        get_query_engine.cache_clear()

    if get_engine.cache_info().currsize > 0:
        await get_engine().dispose()
        get_engine.cache_clear()
        get_session_factory.cache_clear()
