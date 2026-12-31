"""FastAPI application entrypoint for GraphIntake RAG."""

from __future__ import annotations

from fastapi import FastAPI

from graph_intake.api.routes import router as api_router
from graph_intake.core.config import get_settings
from graph_intake.core.telemetry import configure_telemetry


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance with telemetry."""
    settings = get_settings()
    application = FastAPI(
        title="GraphIntake RAG",
        description="Microsoft Graph Email Intake & LlamaIndex Semantic Engine",
        version="0.1.0",
    )
    application.include_router(api_router)
    configure_telemetry(application, settings)
    return application


app = create_app()
