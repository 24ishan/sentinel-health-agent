-- 001: Expand the existing PostgreSQL alert table before deploying the new ORM.
-- Run once on the verified database with a stop-on-error client (psql -v ON_ERROR_STOP=1).
-- Use a short maintenance window: the lock covers validation and index builds.
-- Any error aborts the transaction. Roll back the failed transaction before retrying.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.clinical_alerts IN ACCESS EXCLUSIVE MODE;

DO $migration$
DECLARE
    original_count bigint;
BEGIN
    -- Expect the inspected legacy columns, including the naive timestamp.
    -- Leave the existing severity rules, patient references and timestamps alone.
    IF EXISTS (
        SELECT 1
        FROM (VALUES
            ('id', 'integer'),
            ('patient_id', 'character varying'),
            ('heart_rate', 'integer'),
            ('status', 'character varying'),
            ('ai_advice', 'text'),
            ('timestamp', 'timestamp without time zone')
        ) AS expected(col, typ)
        LEFT JOIN information_schema.columns AS c
          ON c.table_schema = 'public' AND c.table_name = 'clinical_alerts'
         AND c.column_name = expected.col
        WHERE c.data_type IS DISTINCT FROM expected.typ
           OR (expected.col = 'ai_advice' AND c.is_nullable <> 'YES')
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.clinical_alerts'::regclass AND contype = 'p'
          AND pg_get_constraintdef(oid) = 'PRIMARY KEY (id)'
    ) THEN
        RAISE EXCEPTION 'Unexpected clinical_alerts baseline; check columns, nullable advice and primary key';
    END IF;

    SELECT count(*) INTO original_count FROM public.clinical_alerts;

    -- No backfill of event identity or time. Old writers omit all these fields
    -- and stay outside the queue. New writers must opt in explicitly as PENDING.
    -- Conflicting column, constraint or index names must fail rather than be skipped.
    ALTER TABLE public.clinical_alerts
        ADD COLUMN event_id uuid,
        ADD COLUMN event_timestamp timestamptz,
        ADD COLUMN enrichment_status varchar(20) NOT NULL DEFAULT 'LEGACY',
        ADD COLUMN enrichment_attempts integer NOT NULL DEFAULT 0,
        ADD COLUMN next_retry_at timestamptz,
        ADD COLUMN lease_expires_at timestamptz,
        ADD COLUMN lease_token uuid,
        ADD COLUMN last_error_code varchar(64),
        ADD COLUMN enriched_at timestamptz,
        ADD CONSTRAINT uq_clinical_alerts_event_id UNIQUE (event_id),
        ADD CONSTRAINT ck_clinical_alerts_enrichment_status CHECK (
            enrichment_status IN ('LEGACY', 'PENDING', 'PROCESSING', 'RETRY_PENDING', 'COMPLETED', 'FAILED')
        ),
        ADD CONSTRAINT ck_clinical_alerts_event_identity CHECK (
            enrichment_status = 'LEGACY' OR (event_id IS NOT NULL AND event_timestamp IS NOT NULL)
        ),
        ADD CONSTRAINT ck_clinical_alerts_enrichment_attempts CHECK (enrichment_attempts >= 0),
        ADD CONSTRAINT ck_clinical_alerts_lease CHECK (
            (enrichment_status = 'PROCESSING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
            OR (enrichment_status <> 'PROCESSING' AND lease_token IS NULL AND lease_expires_at IS NULL)
        ),
        ADD CONSTRAINT ck_clinical_alerts_retry_schedule CHECK (
            (enrichment_status = 'RETRY_PENDING') = (next_retry_at IS NOT NULL)
        ),
        ADD CONSTRAINT ck_clinical_alerts_completed CHECK (
            enrichment_status <> 'COMPLETED'
            OR (ai_advice IS NOT NULL AND ai_advice ~ '[^[:space:]]' AND enriched_at IS NOT NULL)
        );

    CREATE INDEX ix_clinical_alerts_pending ON public.clinical_alerts (id)
        WHERE enrichment_status = 'PENDING';
    CREATE INDEX ix_clinical_alerts_retry_due ON public.clinical_alerts (next_retry_at, id)
        WHERE enrichment_status = 'RETRY_PENDING';
    CREATE INDEX ix_clinical_alerts_expired_lease ON public.clinical_alerts (lease_expires_at, id)
        WHERE enrichment_status = 'PROCESSING';

    IF (SELECT count(*) FROM public.clinical_alerts) <> original_count OR EXISTS (
        SELECT 1 FROM public.clinical_alerts
        WHERE enrichment_status <> 'LEGACY' OR enrichment_attempts <> 0
           OR event_id IS NOT NULL OR event_timestamp IS NOT NULL
           OR next_retry_at IS NOT NULL OR lease_expires_at IS NOT NULL
           OR lease_token IS NOT NULL OR last_error_code IS NOT NULL OR enriched_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'Alert count or legacy enrichment defaults failed validation';
    END IF;
END;
$migration$;

COMMIT;
