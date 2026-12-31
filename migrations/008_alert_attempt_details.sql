-- Optional, additive observation tables. Requires 007. No historical backfill.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE public.alert_attempt_details (
    alert_id integer NOT NULL,
    attempt integer NOT NULL,
    PRIMARY KEY (alert_id, attempt),
    FOREIGN KEY (alert_id, attempt)
        REFERENCES public.alert_enrichment_attempts(alert_id, attempt),
    model text CHECK (model IN ('llama3.2', 'llama3.2:latest')),
    total_duration bigint CHECK (total_duration >= 0),
    load_duration bigint CHECK (load_duration >= 0),
    prompt_eval_duration bigint CHECK (prompt_eval_duration >= 0),
    eval_duration bigint CHECK (eval_duration >= 0),
    prompt_eval_count bigint CHECK (prompt_eval_count >= 0),
    eval_count bigint CHECK (eval_count >= 0)
);

CREATE TABLE public.alert_retrieval_hits (
    alert_id integer NOT NULL,
    attempt integer NOT NULL,
    rank integer NOT NULL CHECK (rank IN (1, 2)),
    PRIMARY KEY (alert_id, attempt, rank),
    FOREIGN KEY (alert_id, attempt)
        REFERENCES public.alert_attempt_details(alert_id, attempt),
    chunk_ref text CHECK (chunk_ref ~ '^[0-9a-f]{32}$'),
    cosine_distance double precision CHECK (cosine_distance BETWEEN 0 AND 2)
);

COMMIT;
