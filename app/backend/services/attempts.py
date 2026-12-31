"""Optional, content-free observations. These tables never join Base.metadata."""

from dataclasses import dataclass, fields
from hashlib import sha256
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    DateTime,
    Double,
    Integer,
    MetaData,
    String,
    column,
    func,
    table,
    update,
)
from sqlalchemy.exc import SQLAlchemyError

from app.operations import AttemptDetails, RetrievalHit

USAGE_FIELDS = (
    "total_duration",
    "load_duration",
    "prompt_eval_duration",
    "eval_duration",
    "prompt_eval_count",
    "eval_count",
)
DETAILS = table(
    "alert_attempt_details",
    column("alert_id", Integer),
    column("attempt", Integer),
    column("model", String),
    *(column(key, BigInteger) for key in USAGE_FIELDS),
    schema="public",
)
HITS = table(
    "alert_retrieval_hits",
    column("alert_id", Integer),
    column("attempt", Integer),
    column("rank", Integer),
    column("chunk_ref", String),
    column("cosine_distance", Double),
    schema="public",
)


def _chunk_ref(identifier):
    if not isinstance(identifier, str):
        return None
    try:
        return sha256(UUID(identifier).bytes).hexdigest()[:32]
    except ValueError:
        return None


ATTEMPTS = table(
    "alert_enrichment_attempts",
    column("alert_id", Integer),
    column("attempt", Integer),
    column("claimed_at", DateTime(timezone=True)),
    column("finished_at", DateTime(timezone=True)),
    column("outcome", String),
    column("context_outcome", String),
    column("retrieval_outcome", String),
    column("retrieval_ns", BigInteger),
    column("documents", Integer),
    column("generation_outcome", String),
    column("generation_ns", BigInteger),
    column("error", String),
    column("retry_at", DateTime(timezone=True)),
    schema="public",
)


@dataclass(slots=True)
class Measurements:
    context_outcome: str | None = None
    retrieval_outcome: str | None = None
    retrieval_ns: int | None = None
    documents: int | None = None
    generation_outcome: str | None = None
    generation_ns: int | None = None
    details: AttemptDetails | None = None

    def observe_hits(self, pairs):
        hits = []
        for rank, (doc, distance) in enumerate(pairs, 1):
            valid = type(distance) in (float, int) and 0 <= distance <= 2
            hits.append(
                RetrievalHit(
                    rank=rank,
                    chunk_ref=_chunk_ref(doc.id),
                    cosine_distance=distance if valid else None,
                )
            )
        self.details = AttemptDetails(hits=hits)

    def observe_generation(self, info):
        if not isinstance(info, dict) or info.get("done") is not True:
            return
        model = info.get("model")
        self.details = AttemptDetails(
            hits=self.details.hits,
            model=model if model in ("llama3.2", "llama3.2:latest") else None,
            **{
                key: value
                for key in USAGE_FIELDS
                if type(value := info.get(key)) is int and 0 <= value < 2**63
            },
        )


def qualified_alerts(alerts):
    if alerts.name != "clinical_alerts":
        raise ValueError("Attempt tracking requires public.clinical_alerts")
    return alerts.to_metadata(MetaData(), schema="public")


async def interrupt(session, alert_ids):
    # Caller holds the alert locks. Never assign a guessed end time to lost work.
    t = ATTEMPTS.c
    await session.execute(
        update(ATTEMPTS)
        .where(t.alert_id.in_(alert_ids), t.outcome == "INCOMPLETE")
        .values(outcome="INTERRUPTED")
    )


async def begin(session, job):
    if job.attempts > 1:
        await interrupt(session, [job.alert_id])
    result = await session.scalar(
        ATTEMPTS.insert()
        .values(alert_id=job.alert_id, attempt=job.attempts)
        .returning(ATTEMPTS.c.attempt)
    )
    if result != job.attempts:
        raise SQLAlchemyError("Attempt claim was not recorded")


async def finish(session, alerts, job, error):
    # Read the actual transition and schedule back from the locked alert row.
    t, a = ATTEMPTS.c, alerts.c
    result = await session.scalar(
        update(ATTEMPTS)
        .where(
            t.alert_id == job.alert_id,
            t.outcome == "INCOMPLETE",
            a.id == t.alert_id,
            a.enrichment_attempts == t.attempt,
        )
        .values(
            **{
                f.name: getattr(job.measurements, f.name)
                for f in fields(Measurements)
                if f.name != "details"
            },
            finished_at=func.coalesce(a.enriched_at, func.clock_timestamp()),
            outcome=a.enrichment_status,
            retry_at=a.next_retry_at,
            error="CONTEXT_UNAVAILABLE" if error == "PATIENT_MISSING" else error,
        )
        .returning(t.attempt)
    )
    if result is None:
        raise SQLAlchemyError("Missing active attempt")
    details = job.measurements.details
    if details is None:
        return
    # Use the locked database counter returned above, never a local retry index.
    key = dict(alert_id=job.alert_id, attempt=result)
    saved = await session.scalar(
        DETAILS.insert()
        .values(**key, **details.model_dump(exclude={"hits"}))
        .returning(DETAILS.c.attempt)
    )
    if saved != result or len(details.hits) != (job.measurements.documents or 0):
        raise SQLAlchemyError("Inconsistent attempt details")
    if details.hits:
        rows = await session.scalars(
            HITS.insert()
            .values([key | hit.model_dump() for hit in details.hits])
            .returning(HITS.c.rank)
        )
        if sorted(rows) != list(range(1, len(details.hits) + 1)):
            raise SQLAlchemyError("Missing retrieval hits")
