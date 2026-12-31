"""FastAPI application entrypoint for GraphIntake RAG."""

from __future__ import annotations

from fastapi import FastAPI

from graph_intake.core.config import get_settings


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    settings = get_settings()
    application = FastAPI(
        title="GraphIntake RAG",
        description="Microsoft Graph Email Intake & LlamaIndex Semantic Engine",
        version="0.1.0",
    )

    @application.get("/health")
    def health() -> dict[str, object]:
        """Basic readiness endpoint expanded with dependency checks in later milestones."""
        return {
            "status": "ok",
            "environment": settings.app_env,
            "dependencies": {
                "postgres": "pending",
                "graph_api": settings.graph_base_url,
            },
        }

    return application


app = create_app()
