"""FastAPI application entrypoint for GraphIntake RAG."""

from __future__ import annotations

from fastapi import FastAPI

from graph_intake.api.routes import router as api_router


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    application = FastAPI(
        title="GraphIntake RAG",
        description="Microsoft Graph Email Intake & LlamaIndex Semantic Engine",
        version="0.1.0",
    )
    application.include_router(api_router)
    return application


app = create_app()
