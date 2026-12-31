"""LlamaIndex ingestion pipeline using SentenceWindowNodeParser and PGVectorStore."""

from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

from llama_index.core.embeddings import BaseEmbedding
from llama_index.core.node_parser import SentenceWindowNodeParser
from llama_index.core.schema import BaseNode, Document
from llama_index.vector_stores.postgres import PGVectorStore

from graph_intake.core.telemetry import LLAMAINDEX_INDEXED_NODES
from graph_intake.db.models import Attachment, EmailMessage, EmailThread
from graph_intake.db.repositories import IntakeRepository
from graph_intake.domain import NormalizedAttachment, NormalizedMessage
from graph_intake.rag.extractors import extract_attachment_sections

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _split_sentences(text: str) -> list[str]:
    """Split text into non-empty sentences offline without requiring NLTK downloads."""
    sentences = [part.strip() for part in _SENTENCE_SPLIT_RE.split(text.strip()) if part.strip()]
    return sentences if sentences else ([text.strip()] if text.strip() else [])


def _deterministic_node_id(seed: str) -> str:
    """Create a deterministic UUID string for idempotent PGVectorStore upserts."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, seed))


class LlamaIndexIngestionPipeline:
    """Parses email bodies and attachments into sentence-windowed PGVectorStore nodes."""

    def __init__(
        self,
        *,
        vector_store: PGVectorStore,
        embed_model: BaseEmbedding,
        window_size: int = 2,
    ) -> None:
        self._vector_store = vector_store
        self._embed_model = embed_model
        self._parser = SentenceWindowNodeParser.from_defaults(
            sentence_splitter=_split_sentences,
            window_size=window_size,
            window_metadata_key="window",
            original_text_metadata_key="original_text",
        )

    def _build_nodes(self, document: Document, seed_prefix: str) -> list[BaseNode]:
        """Split a Document into sentence-window nodes with deterministic IDs."""
        nodes = self._parser.get_nodes_from_documents([document])
        for idx, node in enumerate(nodes):
            node.id_ = _deterministic_node_id(f"{seed_prefix}:{idx}")
        return nodes

    async def _upsert_nodes(self, nodes: list[BaseNode]) -> int:
        """Embed nodes and replace any existing entries with the same deterministic IDs."""
        if not nodes:
            return 0
        texts = [node.get_content() for node in nodes]
        embeddings = await self._embed_model.aget_text_embedding_batch(texts)
        for node, emb in zip(nodes, embeddings, strict=True):
            node.embedding = emb

        node_ids = [node.node_id for node in nodes]
        # Delete matching deterministic IDs first because PGVectorStore.async_add inserts raw rows.
        await self._vector_store.adelete_nodes(node_ids=node_ids)
        await self._vector_store.async_add(nodes)
        return len(nodes)

    async def ingest_message(
        self,
        *,
        repo: IntakeRepository,
        thread: EmailThread,
        stored_message: EmailMessage,
        normalized_message: NormalizedMessage,
        attachments: list[tuple[Attachment, NormalizedAttachment]],
    ) -> int:
        """Index email body and non-indexed attachments into PGVectorStore."""
        all_nodes: list[BaseNode] = []
        base_metadata: dict[str, Any] = {
            "tenant_id": str(thread.tenant_id),
            "mailbox_id": str(thread.mailbox_id),
            "matter_ref": thread.matter_ref or "",
            "thread_id": str(thread.id),
            "message_id": str(stored_message.id),
            "internet_message_id": stored_message.internet_message_id,
            "sender": stored_message.sender_email,
            "subject": thread.subject,
        }

        body = normalized_message.body_text.strip()
        excluded_keys = [
            "tenant_id",
            "mailbox_id",
            "thread_id",
            "message_id",
            "internet_message_id",
            "content_sha256",
            "window",
            "original_text",
        ]
        if body:
            body_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
            body_doc = Document(
                doc_id=_deterministic_node_id(f"body:{stored_message.id}:{body_sha}"),
                text=body,
                metadata={
                    **base_metadata,
                    "source_type": "email_body",
                    "attachment_name": "",
                    "page_number": 0,
                    "content_sha256": body_sha,
                },
                excluded_llm_metadata_keys=excluded_keys,
                excluded_embed_metadata_keys=excluded_keys,
            )
            body_nodes = self._build_nodes(body_doc, f"body:{stored_message.id}:{body_sha}")
            LLAMAINDEX_INDEXED_NODES.labels(source_type="email_body").inc(len(body_nodes))
            all_nodes.extend(body_nodes)

        indexed_attachments = 0
        newly_indexed_ids: list[uuid.UUID] = []

        for stored_att, raw_att in attachments:
            if stored_att.index_status == "indexed":
                # Guard against duplicate embedding work when a message is re-processed.
                continue

            sections = extract_attachment_sections(
                filename=raw_att.filename,
                content_type=raw_att.content_type,
                data=raw_att.content_bytes,
            )
            if not sections:
                await repo.mark_attachment_indexed(stored_att.id, status="skipped")
                continue

            for sec in sections:
                doc_seed = f"att:{stored_message.id}:{raw_att.sha256}:p{sec.page_number}"
                att_doc = Document(
                    doc_id=_deterministic_node_id(doc_seed),
                    text=sec.text,
                    metadata={
                        **base_metadata,
                        "source_type": "attachment",
                        "attachment_name": raw_att.filename,
                        "page_number": sec.page_number,
                        "content_sha256": raw_att.sha256,
                    },
                    excluded_llm_metadata_keys=excluded_keys,
                    excluded_embed_metadata_keys=excluded_keys,
                )
                att_nodes = self._build_nodes(att_doc, doc_seed)
                LLAMAINDEX_INDEXED_NODES.labels(source_type="attachment").inc(len(att_nodes))
                all_nodes.extend(att_nodes)

            newly_indexed_ids.append(stored_att.id)
            indexed_attachments += 1

        if all_nodes:
            await self._upsert_nodes(all_nodes)

        for att_id in newly_indexed_ids:
            await repo.mark_attachment_indexed(att_id, status="indexed")

        return indexed_attachments
