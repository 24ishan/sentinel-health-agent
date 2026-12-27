"""
Sentinel Health Agent — FastAPI application entry point.

Responsibilities (only):
  1. Run startup / shutdown lifecycle via `lifespan`
  2. Create the FastAPI `app` instance
  3. Register all routers with `app.include_router`

All business logic lives in dedicated modules:
  - app.backend.database        → engine & session factory
  - app.backend.services.*      → business services
  - app.backend.routers.*       → HTTP route handlers
"""

import asyncio
from contextlib import asynccontextmanager
from importlib import import_module

from fastapi import FastAPI

from app import setup_logging
from app.backend.database import AsyncSessionLocal, engine, validate_database_url
from app.backend.routers import core as core_router
from app.backend.routers import patients as patients_router
from app.backend.routers import chatbot as chatbot_router
from app.utils.config import validate_enrichment_settings

logger = setup_logging()
validate_database_url()

RAG_INIT_TIMEOUT = 30.0
RAG_CLOSE_TIMEOUT = 15.0


async def _close_rag(rag, owner=None):
    try:
        async with asyncio.timeout(RAG_CLOSE_TIMEOUT):
            if owner is None:
                await rag.close()
            else:
                owner.stop_admission()
                operations = [owner.aclose()]
                if rag is not None:
                    operations.append(rag.close())
                cleanup = asyncio.gather(*operations, return_exceptions=True)
                if any(
                    isinstance(item, BaseException)
                    for item in await asyncio.shield(cleanup)
                ):
                    raise RuntimeError("Incomplete API model cleanup")
    except Exception:
        logger.error("API RAG cleanup failed")


async def _initialize_rag(app: FastAPI) -> None:
    """Publish only a fully initialized service. Failed setup needs a restart."""
    rag = None
    try:
        async with asyncio.timeout(RAG_INIT_TIMEOUT):
            validate_enrichment_settings()
            # Offload cold imports only. Keep resource ownership on this loop.
            module = await asyncio.to_thread(
                import_module, "app.backend.services.rag_service"
            )
            if getattr(app.state, "model_gateway_factory", None) is None:
                rag = module.MedicalRAG()
            else:
                from app.backend.model_gateway.legacy import api_models

                rag = module.MedicalRAG(shared_gateway=api_models(app.state))
            await rag.initialize()
        app.state.rag_service = rag
        app.state.rag_status = "initialized"
    except Exception:
        logger.warning("API RAG unavailable")
    finally:
        if app.state.rag_service is None:
            app.state.rag_status = "unavailable"
            if rag is not None:
                await _close_rag(rag)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Serve database routes immediately while optional AI initializes once."""
    app.state.session_factory = AsyncSessionLocal
    app.state.engine = engine
    app.state.chatbot_graphs = {}
    app.state.model_owner = None
    app.state.rag_service = None
    app.state.rag_status = "initializing"
    try:
        task = asyncio.create_task(_initialize_rag(app))
        app.state.rag_task = task
        try:
            yield
        finally:
            # Do not interrupt cleanup of a failed initialization.
            if app.state.rag_status == "initializing" and not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            rag = app.state.rag_service
            app.state.rag_service = None
            app.state.rag_status = "unavailable"
            owner = app.state.model_owner
            if rag is not None or owner is not None:
                await _close_rag(rag, owner)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Application instance
# ---------------------------------------------------------------------------
app = FastAPI(
    title="Sentinel Health Agent",
    description=(
        "AI-powered real-time clinical alert monitoring "
        "with RAG + LangGraph nurse chatbot."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# Router registration — each domain owns its own router file
# ---------------------------------------------------------------------------
app.include_router(core_router.router)
app.include_router(patients_router.router)
app.include_router(chatbot_router.router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.backend.main:app", host="0.0.0.0", port=8000, reload=False)
