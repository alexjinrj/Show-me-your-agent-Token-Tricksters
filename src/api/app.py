"""FastAPI application factory assembling lifespan context, routes, and static SPA assets."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request

from api.context import DemoContext
from api.encoding import DecimalJSONResponse
from api.settings import Settings, load_settings


def get_context(request: Request) -> DemoContext:
    """Return the initialized DemoContext attached to FastAPI application state."""

    context = getattr(request.app.state, "context", None)
    if not isinstance(context, DemoContext):  # pragma: no cover - defensive
        raise RuntimeError("demo context is not initialized")
    return context


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory for the Business Coordinator API and browser UI."""

    resolved = settings if settings is not None else load_settings()

    # Step 1: Bootstrap SQLite StateStore, base DataSnapshot, and LangGraph AgentRuntime on startup.
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        from api.runtime import build_runtime

        app.state.context = DemoContext.bootstrap(resolved)
        app.state.runtime = build_runtime(app.state.context)

        # Optional cold-start LLM connectivity probe (non-blocking; logs connected/fallback/error).
        if (
            app.state.runtime.llm_client is not None
            and os.getenv("BC_VALIDATE_LLM_ON_STARTUP", "1") != "0"
        ):
            logger = logging.getLogger("business_coordinator.startup")
            try:
                health = app.state.runtime.check_llm_health(force=True)
                if health.get("status") in {"connected", "degraded_fallback"}:
                    logger.info("LLM connectivity validated: %s", health)
                else:
                    logger.warning("LLM connectivity check warning: %s", health)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("LLM cold-start health probe failed unexpectedly: %s", exc)
        try:
            yield
        finally:
            app.state.runtime.close()

    # Step 2: Instantiate FastAPI with deterministic Decimal JSON serialization.
    app = FastAPI(
        title="Business Coordinator Demo",
        version="0.1.0",
        default_response_class=DecimalJSONResponse,
        lifespan=lifespan,
    )
    app.state.settings = resolved

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    # Step 3: Mount all domain routers (imported locally to avoid circular import of get_context).
    from api.routes import ALL_ROUTERS

    for router in ALL_ROUTERS:
        app.include_router(router)

    # Step 4: Serve the static browser SPA at root after API routes take precedence.
    _mount_static(app, resolved.web_dir)

    return app


def _mount_static(app: FastAPI, web_dir: Path) -> None:
    from fastapi.staticfiles import StaticFiles

    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="frontend")
