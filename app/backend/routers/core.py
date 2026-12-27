"""
Core API router — health checks, alert history, document upload.

Endpoints that are not patient-CRUD or chatbot-specific live here.
All routes are registered on `router`; `main.py` mounts it via
`app.include_router(core_router.router)`.
"""

import asyncio
import os
import shutil
import uuid
from datetime import datetime, timezone
from importlib import import_module
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import setup_logging
from app.backend.schemas import ClinicalAlertResponse, UploadResponse
from app.backend.model_gateway.budget import model_budget
from app.backend.services.history import AlertHistory

logger = setup_logging()

router = APIRouter(tags=["Core"])


DB_TIMEOUT = 3.0
RAG_PROBE_TIMEOUT = 16.0
INDEX_SETUP_TIMEOUT = 15.0


async def _run_indexing(manager, file_path: str) -> None:
    try:
        result = await manager.index_file(file_path)
        if result["status"] == "failed":
            logger.error("Background indexing failed")
    except Exception:
        logger.error("Background indexing failed")
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)


@router.get("/")
async def status():
    """Root endpoint — confirms the agent is running."""
    return {"status": "Agent Active", "version": "1.0.0"}


@router.get("/health")
async def health_check(request: Request):
    """Readiness of this API and its database only."""
    try:
        async with asyncio.timeout(DB_TIMEOUT):
            async with request.app.state.session_factory() as session:
                await session.execute(text("SELECT 1"))
        ready = True
    except Exception:
        logger.warning("API database check failed")
        ready = False
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "healthy" if ready else "unhealthy",
            "api_ready": ready,
            "database_connected": ready,
            "kafka_connected": None,
            "kafka_task_running": None,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )


@router.get("/health/rag")
async def rag_health_check(request: Request):
    state = request.app.state
    if state.rag_service is None:
        report = {"status": state.rag_status}
    else:
        try:
            async with model_budget(RAG_PROBE_TIMEOUT):
                report = await state.rag_service.health_check()
        except Exception:
            logger.warning("API RAG probe failed")
            report = {"status": "unhealthy"}
    return {
        **report,
        "initialization": state.rag_status,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/history", response_model=List[ClinicalAlertResponse])
async def get_alert_history(
    request: Request,
    limit: int = 10,
    patient_id: Optional[str] = None,
):
    """Retrieve recent clinical alerts. If patient_id is omitted, returns all patients."""
    session_factory = request.app.state.session_factory
    history_svc = AlertHistory(session_factory)
    return await history_svc.get_alert_history(limit, patient_id)


@router.post("/upload", response_model=UploadResponse)
async def upload_document(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
) -> UploadResponse:
    """
    Upload a PDF file for medical knowledge indexing.

    Confirm indexing dependencies before scheduling the PDF. The response
    acknowledges acceptance only. Parsing and indexing run in the background.
    """
    if not file.filename or not file.filename.endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    # Indexing can bootstrap a missing table and needs embeddings, not chat.
    try:
        from app.utils.config import OLLAMA_HOST, VECTOR_TABLE_NAME

        async with model_budget(INDEX_SETUP_TIMEOUT):
            module = await asyncio.to_thread(import_module, "app.vector_db.ingest_pdf")
            state = request.app.state
            options = {}
            if getattr(state, "model_gateway_factory", None) is not None:
                from app.backend.model_gateway.legacy import api_models

                options["gateway"] = api_models(state)
            manager = await module.PostgresRAGManager.create(
                state.engine, VECTOR_TABLE_NAME, OLLAMA_HOST, **options
            )
    except Exception:
        logger.warning("PDF indexing unavailable")
        raise HTTPException(status_code=503, detail="Indexing unavailable") from None

    temp_id = str(uuid.uuid4())
    # The indexer uses the basename as chunk source metadata.
    temp_path = f"temp_{temp_id}_{os.path.basename(file.filename)}"
    try:
        with open(temp_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except OSError:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise HTTPException(status_code=500, detail="Failed to save file") from None

    background_tasks.add_task(_run_indexing, manager, temp_path)
    return UploadResponse(
        message=f"File '{file.filename}' accepted for background indexing.",
        status="Indexing scheduled",
        job_id=temp_id,
    )
