"""Generate advice from a claimed alert without writing alert state.

The caller owns deadlines, retries, lease checks and the initialized RAG
backend. Each attempt reads current patient information independently.
"""

from dataclasses import asdict, dataclass, field
from typing import Protocol

from asyncpg import InterfaceError, PostgresError
from httpx import HTTPError, TimeoutException
from langchain_core.documents import Document
from ollama import RequestError, ResponseError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.backend.services.enrichment_store import ClaimedJob, ErrorCode
from app.backend.services.prompts import ClinicalPrompts

_TIMEOUTS = (TimeoutError, PoolTimeout, TimeoutException)
_DATABASE_ERRORS = (SQLAlchemyError, InterfaceError, PostgresError, OSError)
# Ollama can also raise ValueError for an empty stream or malformed response.
_BACKEND_ERRORS = (
    HTTPError,
    RequestError,
    ResponseError,
    OSError,
    RuntimeError,
    ValueError,
)
_RETRIEVAL_ERRORS = _DATABASE_ERRORS + _BACKEND_ERRORS


class AdviceBackend(Protocol):
    async def retrieve_guidelines(self, heart_rate: int) -> list[Document]: ...

    async def generate_once(self, prompt: str) -> str: ...


@dataclass(frozen=True, slots=True)
class GeneratedAdvice:
    """Structurally valid text only. Clinical correctness is not evaluated."""

    advice: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class RetryableFailure:
    code: ErrorCode


@dataclass(frozen=True, slots=True)
class PermanentFailure:
    code: ErrorCode


GenerationOutcome = GeneratedAdvice | RetryableFailure | PermanentFailure


@dataclass(frozen=True, slots=True, repr=False)
class _PatientContext:
    patient_name: str
    gender: str
    dob: str
    allergies: str
    current_medications: str
    chronic_conditions: str
    notes: str


def _known(value: str | None) -> str:
    return value if value and value.strip() else "Unknown"


class AlertEnrichment:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        backend: AdviceBackend,
    ) -> None:
        self._sessions = session_factory
        self._backend = backend

    async def _load_context(self, patient_id: str) -> _PatientContext | None:
        from app.backend.models import MedicalHistory, Patient

        # One statement keeps patient and optional history in the same snapshot.
        query = (
            select(
                Patient.full_name,
                Patient.gender,
                Patient.date_of_birth,
                MedicalHistory.allergies,
                MedicalHistory.current_medications,
                MedicalHistory.chronic_conditions,
                MedicalHistory.notes,
            )
            .select_from(Patient)
            .outerjoin(MedicalHistory, MedicalHistory.patient_id == Patient.id)
            .where(Patient.id == patient_id)
        )
        async with self._sessions() as session:
            row = (await session.execute(query)).one_or_none()
            if row is None:
                return None
            return _PatientContext(
                patient_name=_known(row.full_name),
                gender=_known(row.gender),
                dob=row.date_of_birth.isoformat() if row.date_of_birth else "Unknown",
                allergies=_known(row.allergies),
                current_medications=_known(row.current_medications),
                chronic_conditions=_known(row.chronic_conditions),
                notes=_known(row.notes),
            )

    async def generate(self, job: ClaimedJob) -> GenerationOutcome:
        """Run one attempt. Only operational failures become sanitized outcomes."""
        try:
            patient = await self._load_context(job.patient_id)
        except _TIMEOUTS:
            return RetryableFailure(ErrorCode.TIMEOUT)
        except _DATABASE_ERRORS:
            return RetryableFailure(ErrorCode.CONTEXT_UNAVAILABLE)
        if patient is None:
            return PermanentFailure(ErrorCode.PATIENT_MISSING)

        try:
            docs = await self._backend.retrieve_guidelines(job.heart_rate)
        except _TIMEOUTS:
            return RetryableFailure(ErrorCode.TIMEOUT)
        except _RETRIEVAL_ERRORS:
            return RetryableFailure(ErrorCode.RETRIEVAL_FAILED)

        context = "\n".join(doc.page_content for doc in docs or [])
        if not context.strip():
            return RetryableFailure(ErrorCode.RETRIEVAL_FAILED)
        prompt = ClinicalPrompts.get_enriched_advice_prompt(
            context=context, heart_rate=job.heart_rate, **asdict(patient)
        )
        try:
            advice = await self._backend.generate_once(prompt)
        except _TIMEOUTS:
            return RetryableFailure(ErrorCode.TIMEOUT)
        except _BACKEND_ERRORS:
            return RetryableFailure(ErrorCode.INFERENCE_FAILED)

        # PostgreSQL text cannot store NULs or unpaired Unicode surrogates.
        if not isinstance(advice, str) or not advice.strip() or "\x00" in advice:
            return RetryableFailure(ErrorCode.INVALID_ADVICE)
        try:
            advice.encode("utf-8")
        except UnicodeEncodeError:
            return RetryableFailure(ErrorCode.INVALID_ADVICE)
        return GeneratedAdvice(advice)
