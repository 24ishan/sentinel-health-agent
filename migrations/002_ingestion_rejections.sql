-- 002: Record permanent Kafka rejections without storing record bodies.
-- Run once with a stop-on-error client. An existing object must fail visibly.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE public.ingestion_rejections (
    id bigserial PRIMARY KEY,
    source_topic varchar(249) NOT NULL,
    source_partition integer NOT NULL,
    source_offset bigint NOT NULL,
    event_id uuid,
    error_code varchar(32) NOT NULL,
    payload_sha256 varchar(64) NOT NULL,
    rejected_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_ingestion_rejections_source
        UNIQUE (source_topic, source_partition, source_offset),
    CONSTRAINT ck_ingestion_rejections_topic CHECK (
        source_topic ~ '^[A-Za-z0-9._-]+$' AND source_topic NOT IN ('.', '..')
    ),
    CONSTRAINT ck_ingestion_rejections_partition CHECK (source_partition >= 0),
    CONSTRAINT ck_ingestion_rejections_offset CHECK (source_offset >= 0),
    CONSTRAINT ck_ingestion_rejections_code CHECK (
        error_code IN ('MALFORMED_JSON', 'INVALID_ENCODING', 'INVALID_EVENT',
                       'UNKNOWN_PATIENT', 'EVENT_ID_CONFLICT')
    ),
    CONSTRAINT ck_ingestion_rejections_sha256 CHECK (payload_sha256 ~ '^[0-9a-f]{64}$')
);

COMMIT;
