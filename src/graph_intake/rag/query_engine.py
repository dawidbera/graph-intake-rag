"""LlamaIndex grounded query engine, LLM adapters, and draft reply synthesis."""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

from llama_index.core import VectorStoreIndex
from llama_index.core.base.llms.types import CompletionResponse, CompletionResponseGen, LLMMetadata
from llama_index.core.embeddings import BaseEmbedding
from llama_index.core.llms import CustomLLM
from llama_index.core.llms.llm import LLM
from llama_index.core.postprocessor import MetadataReplacementPostProcessor
from llama_index.core.schema import NodeWithScore
from llama_index.core.vector_stores import ExactMatchFilter, MetadataFilter, MetadataFilters
from llama_index.llms.anthropic import Anthropic
from llama_index.llms.openai import OpenAI
from llama_index.vector_stores.postgres import PGVectorStore

from graph_intake.core.config import Settings
from graph_intake.core.telemetry import QUERY_LATENCY_SECONDS

_QUERY_MARKER = "Query:"
_CONTEXT_SPLIT_RE = re.compile(r"Context information is below\.\s*-+\s*", re.IGNORECASE)


class GroundedMockLLM(CustomLLM):
    """Deterministic offline LLM synthesizing grounded responses from retrieved context."""

    @property
    def metadata(self) -> LLMMetadata:
        """Expose token budget metadata required by LlamaIndex synthesizers."""
        return LLMMetadata(
            context_window=8192,
            num_output=512,
            model_name="grounded-mock-llm-v1",
        )

    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        """Extract retrieved context snippets from the LlamaIndex prompt deterministically."""
        del formatted, kwargs
        context_block = prompt
        split_parts = _CONTEXT_SPLIT_RE.split(prompt, maxsplit=1)
        if len(split_parts) == 2:
            context_block = split_parts[1]

        if "Given the context information" in context_block:
            context_block = context_block.split("Given the context information", 1)[0]
        elif _QUERY_MARKER in context_block:
            context_block = context_block.split(_QUERY_MARKER, 1)[0]

        metadata_prefixes = (
            "tenant_id:",
            "mailbox_id:",
            "matter_ref:",
            "thread_id:",
            "message_id:",
            "internet_message_id:",
            "sender:",
            "subject:",
            "source_type:",
            "attachment_name:",
            "page_number:",
            "content_sha256:",
            "file_path:",
        )
        lines = [
            line.strip()
            for line in context_block.splitlines()
            if line.strip()
            and not line.strip().startswith("---")
            and not line.strip().lower().startswith(metadata_prefixes)
        ]
        excerpt = " ".join(lines[:6]).strip()
        if not excerpt:
            return CompletionResponse(
                text="No indexed context matched this query within the tenant scope."
            )
        return CompletionResponse(text=f"Based on the indexed matter records: {excerpt}")

    def stream_complete(
        self, prompt: str, formatted: bool = False, **kwargs: Any
    ) -> CompletionResponseGen:
        """Stream a single grounded completion chunk."""
        yield self.complete(prompt, formatted=formatted, **kwargs)


def build_llm(settings: Settings) -> LLM:
    """Instantiate configured LLM adapter (mock, openai, or anthropic)."""
    if settings.llm_provider == "openai":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")
        return OpenAI(model=settings.openai_model, api_key=settings.openai_api_key)
    if settings.llm_provider == "anthropic":
        if not settings.anthropic_api_key:
            raise ValueError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
        return Anthropic(model=settings.anthropic_model, api_key=settings.anthropic_api_key)
    return GroundedMockLLM()


@dataclass(frozen=True)
class CitationItem:
    """Verifiable source citation extracted from a retrieved LlamaIndex node."""

    source_type: str
    filename: str
    message_id: str
    snippet: str
    score: float
    page_number: int


@dataclass(frozen=True)
class GroundedQueryResult:
    """Grounded answer paired with structured source citations."""

    answer: str
    citations: list[CitationItem]


def _extract_citations(source_nodes: list[NodeWithScore]) -> list[CitationItem]:
    """Convert LlamaIndex retrieved nodes into normalized API citation records."""
    citations: list[CitationItem] = []
    for item in source_nodes:
        meta = item.node.metadata
        source_type = str(meta.get("source_type") or "email_body")
        attachment_name = str(meta.get("attachment_name") or "")
        filename = attachment_name if attachment_name else str(meta.get("subject") or "email")
        message_id = str(meta.get("message_id") or "")
        raw_page = meta.get("page_number", 0)
        page_number = int(raw_page) if isinstance(raw_page, (int, float, str)) else 0
        snippet = str(meta.get("original_text") or item.node.get_content()).strip()[:320]
        score = float(item.score) if item.score is not None else 0.0
        citations.append(
            CitationItem(
                source_type=source_type,
                filename=filename,
                message_id=message_id,
                snippet=snippet,
                score=round(score, 4),
                page_number=page_number,
            )
        )
    return citations


class GroundedQueryEngine:
    """Tenant-isolated LlamaIndex query and grounded draft reply generator."""

    def __init__(
        self,
        *,
        vector_store: PGVectorStore,
        embed_model: BaseEmbedding,
        llm: LLM,
    ) -> None:
        self._vector_store = vector_store
        self._embed_model = embed_model
        self._llm = llm
        self._index = VectorStoreIndex.from_vector_store(
            vector_store=vector_store,
            embed_model=embed_model,
        )

    def _build_filters(
        self,
        *,
        tenant_id: uuid.UUID,
        matter_ref: str | None = None,
        thread_id: uuid.UUID | None = None,
    ) -> MetadataFilters:
        """Construct strict MetadataFilters enforcing tenant_id isolation."""
        filters: list[MetadataFilter | MetadataFilters] = [
            ExactMatchFilter(key="tenant_id", value=str(tenant_id))
        ]
        if matter_ref is not None:
            filters.append(ExactMatchFilter(key="matter_ref", value=matter_ref))
        if thread_id is not None:
            filters.append(ExactMatchFilter(key="thread_id", value=str(thread_id)))
        return MetadataFilters(filters=filters)

    async def query(
        self,
        *,
        tenant_id: uuid.UUID,
        query_text: str,
        matter_ref: str | None = None,
        thread_id: uuid.UUID | None = None,
        top_k: int = 5,
    ) -> GroundedQueryResult:
        """Execute a tenant-filtered hybrid query with sentence-window expansion."""
        filters = self._build_filters(
            tenant_id=tenant_id,
            matter_ref=matter_ref,
            thread_id=thread_id,
        )
        engine = self._index.as_query_engine(
            llm=self._llm,
            similarity_top_k=top_k,
            filters=filters,
            vector_store_query_mode="hybrid",
            node_postprocessors=[MetadataReplacementPostProcessor(target_metadata_key="window")],
        )
        started = time.perf_counter()
        try:
            response = await engine.aquery(query_text)
        finally:
            QUERY_LATENCY_SECONDS.observe(time.perf_counter() - started)
        source_nodes = list(getattr(response, "source_nodes", []) or [])
        citations = _extract_citations(source_nodes)
        answer_text = str(response).strip()
        if not citations:
            answer_text = "No matching records were found for this tenant."
        return GroundedQueryResult(answer=answer_text, citations=citations)

    async def generate_draft_reply(
        self,
        *,
        tenant_id: uuid.UUID,
        thread_id: uuid.UUID,
        subject: str,
        instructions: str,
        matter_ref: str | None = None,
    ) -> GroundedQueryResult:
        """Synthesize a grounded email draft reply citing specific source documents."""
        prompt = (
            f"Draft a concise, professional legal reply for thread '{subject}'. "
            f"Attorney instructions: {instructions}"
        )
        result = await self.query(
            tenant_id=tenant_id,
            query_text=prompt,
            matter_ref=matter_ref,
            thread_id=thread_id,
            top_k=5,
        )
        citation_refs = [
            (
                f"[{c.source_type}: {c.filename}, p.{c.page_number}]"
                if c.source_type == "attachment" and c.page_number > 0
                else f"[{c.source_type}: {c.filename}]"
            )
            for c in result.citations
        ]
        unique_refs = list(dict.fromkeys(citation_refs))
        sources_footer = f"\n\nSources: {' '.join(unique_refs)}" if unique_refs else ""
        draft_body = (
            f"Subject: Re: {subject}\n\n"
            f"Hello,\n\n"
            f"{result.answer}\n\n"
            f"Instruction addressed: {instructions}"
            f"{sources_footer}\n\n"
            f"Best regards,\nLegal Counsel"
        )
        return GroundedQueryResult(answer=draft_body, citations=result.citations)
