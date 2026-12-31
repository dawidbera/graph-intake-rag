"""OpenTelemetry tracing and Prometheus metrics instrumentation for GraphIntake RAG."""

from __future__ import annotations

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from prometheus_client import Counter, Histogram

from graph_intake.core.config import Settings

SYNC_MESSAGES_TOTAL = Counter(
    "sync_messages_total",
    "Total email messages synchronized from mail providers.",
    ["provider"],
)

LLAMAINDEX_INDEXED_NODES = Counter(
    "llamaindex_indexed_nodes",
    "Total LlamaIndex nodes indexed into PGVectorStore.",
    ["source_type"],
)

QUERY_LATENCY_SECONDS = Histogram(
    "query_latency_seconds",
    "Latency of LlamaIndex grounded query execution in seconds.",
)

_TRACER_INITIALIZED = False


def configure_telemetry(app: FastAPI, settings: Settings) -> None:
    """Attach OpenTelemetry TracerProvider and FastAPI instrumentation once per process."""
    global _TRACER_INITIALIZED
    if not _TRACER_INITIALIZED:
        resource = Resource.create({"service.name": settings.otel_service_name})
        provider = TracerProvider(resource=resource)
        trace.set_tracer_provider(provider)
        _TRACER_INITIALIZED = True

    # Avoid duplicate middleware registration when create_app() is called across tests.
    if not getattr(app.state, "otel_instrumented", False):
        FastAPIInstrumentor.instrument_app(app)
        app.state.otel_instrumented = True
