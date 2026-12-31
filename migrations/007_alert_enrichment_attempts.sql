-- 007: optional workflow metadata. Requires the 001 or fresh alert schema.
-- Run once using a stop-on-error client. No backfill or workflow changes.
BEGIN;
SET LOCAL lock_timeout = '5s';

DO $$
BEGIN
    PERFORM id, enrichment_attempts, enrichment_status, enriched_at, next_retry_at
        FROM public.clinical_alerts LIMIT 0;
END;
$$;

CREATE TABLE public.alert_enrichment_attempts (
    alert_id integer NOT NULL REFERENCES public.clinical_alerts(id),
    attempt integer NOT NULL CHECK (attempt > 0),
    PRIMARY KEY (alert_id, attempt),
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    outcome text NOT NULL DEFAULT 'INCOMPLETE' CHECK (
        outcome IN ('INCOMPLETE','INTERRUPTED','COMPLETED','FAILED','RETRY_PENDING')
    ),
    context_outcome text CHECK (context_outcome IN ('OK','FAILED','TIMEOUT')),
    retrieval_outcome text CHECK (retrieval_outcome IN ('OK','EMPTY','FAILED','TIMEOUT')),
    retrieval_ns bigint CHECK (retrieval_ns >= 0),
    documents integer CHECK (documents >= 0),
    generation_outcome text CHECK (generation_outcome IN ('OK','INVALID','FAILED','TIMEOUT')),
    generation_ns bigint CHECK (generation_ns >= 0),
    error text CHECK (error IN ('TIMEOUT','CONTEXT_UNAVAILABLE','RETRIEVAL_FAILED',
        'INFERENCE_FAILED','INVALID_ADVICE','ATTEMPTS_EXHAUSTED')),
    retry_at timestamptz,
    CHECK ((finished_at IS NULL) = (outcome IN ('INCOMPLETE','INTERRUPTED'))),
    CHECK ((retry_at IS NOT NULL) = (outcome = 'RETRY_PENDING')),
    CHECK ((error IS NOT NULL) = (outcome IN ('FAILED','RETRY_PENDING'))),
    CHECK (finished_at IS NOT NULL OR context_outcome IS NULL),
    CHECK ((retrieval_outcome IS NULL) = (retrieval_ns IS NULL)),
    CHECK ((generation_outcome IS NULL) = (generation_ns IS NULL)),
    CHECK (retrieval_outcome IS NULL OR context_outcome IS NOT DISTINCT FROM 'OK'),
    CHECK (generation_outcome IS NULL OR retrieval_outcome IS NOT DISTINCT FROM 'OK'),
    CHECK ((documents IS NOT NULL) =
           coalesce(retrieval_outcome IN ('OK','EMPTY'), false)),
    CHECK (retrieval_outcome <> 'OK' OR documents > 0),
    CHECK (outcome <> 'COMPLETED' OR generation_outcome IS NOT DISTINCT FROM 'OK')
);

COMMIT;
