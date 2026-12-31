"""LlamaIndex PGVectorStore factory backed by PostgreSQL + pgvector."""

from __future__ import annotations

from llama_index.vector_stores.postgres import PGVectorStore
from sqlalchemy.engine import make_url

from graph_intake.core.config import Settings


def build_pg_vector_store(
    settings: Settings,
    *,
    table_name: str = "llamaindex_intake_nodes",
) -> PGVectorStore:
    """Construct a hybrid-search PGVectorStore with JSONB metadata filtering."""
    parsed = make_url(settings.sync_database_url)
    return PGVectorStore.from_params(
        host=parsed.host or "localhost",
        port=str(parsed.port or 5432),
        database=parsed.database or "graphintake",
        user=parsed.username or "graphintake",
        password=parsed.password or "",
        table_name=table_name,
        embed_dim=settings.embedding_dim,
        hybrid_search=True,
        use_jsonb=True,
        perform_setup=True,
    )
