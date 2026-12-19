-- 003: Standalone knowledge registry. Requires pgvector already installed.
-- Run once with a stop-on-error client. Existing objects must fail visibly.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE public.knowledge_documents (
    id uuid PRIMARY KEY,
    display_name text NOT NULL,
    active_index_id uuid,
    publication_generation bigint NOT NULL DEFAULT 0,
    CONSTRAINT ck_documents_name CHECK (display_name ~ '[^[:space:]]'),
    CONSTRAINT ck_documents_generation CHECK (publication_generation >= 0)
);

CREATE TABLE public.knowledge_revisions (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL,
    content_sha256 varchar(64) NOT NULL,
    source_name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_revisions_source CHECK (
        source_name ~ '[^[:space:]]' AND strpos(source_name, '/') = 0
        AND strpos(source_name, chr(92)) = 0
    ),
    CONSTRAINT fk_revisions_document FOREIGN KEY (document_id)
        REFERENCES public.knowledge_documents (id),
    CONSTRAINT uq_revisions_content UNIQUE (document_id, content_sha256),
    CONSTRAINT uq_revisions_owner UNIQUE (document_id, id),
    CONSTRAINT ck_revisions_hash CHECK (content_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TABLE public.knowledge_indexes (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL,
    revision_id uuid NOT NULL,
    configuration text NOT NULL,
    config_sha256 varchar(64) NOT NULL,
    expected_chunks integer NOT NULL,
    expected_pages integer NOT NULL,
    status varchar(8) NOT NULL,
    attempts integer NOT NULL DEFAULT 1,
    ownership_token uuid,
    lease_expires_at timestamptz,
    captured_generation bigint NOT NULL,
    CONSTRAINT fk_indexes_revision FOREIGN KEY (document_id, revision_id)
        REFERENCES public.knowledge_revisions (document_id, id),
    CONSTRAINT uq_indexes_owner UNIQUE (document_id, id),
    CONSTRAINT uq_indexes_config UNIQUE (revision_id, config_sha256),
    CONSTRAINT ck_indexes_hash CHECK (
        config_sha256 = encode(sha256(convert_to(configuration, 'UTF8')), 'hex')
    ),
    CONSTRAINT ck_indexes_dimension CHECK (
        (configuration::jsonb -> 'dimension') IS NOT DISTINCT FROM '768'::jsonb
    ),
    CONSTRAINT ck_indexes_config_fields CHECK (
        configuration::jsonb ?& ARRAY['parser_name', 'parser_version',
            'embedding_provider', 'model_name', 'model_sha256']
        AND ((configuration::jsonb -> 'preparation') ?&
            ARRAY['version', 'chunk_size', 'chunk_overlap']) IS TRUE
        AND (configuration::jsonb ->> 'model_sha256' ~ '^[0-9a-f]{64}$') IS TRUE
    ),
    CONSTRAINT ck_indexes_counts CHECK (expected_chunks > 0 AND expected_pages > 0),
    CONSTRAINT ck_indexes_status CHECK (status IN ('RESERVED', 'STAGING', 'READY', 'FAILED')),
    CONSTRAINT ck_indexes_attempts CHECK (attempts > 0),
    CONSTRAINT ck_indexes_generation CHECK (captured_generation >= 0),
    CONSTRAINT ck_indexes_ownership CHECK (
        (status IN ('RESERVED', 'STAGING') AND ownership_token IS NOT NULL
            AND lease_expires_at IS NOT NULL)
        OR (status IN ('READY', 'FAILED') AND ownership_token IS NULL
            AND lease_expires_at IS NULL)
    )
);

ALTER TABLE public.knowledge_documents ADD CONSTRAINT fk_documents_active_index
    FOREIGN KEY (id, active_index_id) REFERENCES public.knowledge_indexes (document_id, id);

CREATE TABLE public.knowledge_chunks (
    index_id uuid NOT NULL,
    ordinal integer NOT NULL,
    page_number integer NOT NULL,
    start_offset integer NOT NULL,
    end_offset integer NOT NULL,
    content text NOT NULL,
    embedding vector(768) NOT NULL,
    PRIMARY KEY (index_id, ordinal),
    CONSTRAINT fk_chunks_index FOREIGN KEY (index_id) REFERENCES public.knowledge_indexes (id),
    CONSTRAINT ck_chunks_position CHECK (ordinal >= 0 AND page_number > 0),
    CONSTRAINT ck_chunks_offsets CHECK (
        start_offset >= 0 AND end_offset > start_offset
        AND end_offset - start_offset = char_length(content)
        AND content ~ '[^[:space:]]'
    )
);

CREATE FUNCTION public.guard_knowledge_identity() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME = 'knowledge_revisions' THEN
        RAISE EXCEPTION 'Knowledge revisions are immutable' USING ERRCODE = '23514';
    ELSIF TG_TABLE_NAME = 'knowledge_indexes' THEN
        IF (NEW.id, NEW.document_id, NEW.revision_id, NEW.configuration,
            NEW.config_sha256, NEW.expected_chunks, NEW.expected_pages)
            IS DISTINCT FROM
           (OLD.id, OLD.document_id, OLD.revision_id, OLD.configuration,
            OLD.config_sha256, OLD.expected_chunks, OLD.expected_pages) THEN
            RAISE EXCEPTION 'Index identity and manifest are immutable'
                USING ERRCODE = '23514', CONSTRAINT = 'guard_indexes';
        END IF;
    ELSIF TG_OP = 'INSERT' THEN
        IF NEW.publication_generation <> 0 OR NEW.active_index_id IS NOT NULL THEN
            RAISE EXCEPTION 'Invalid initial generation' USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.id <> OLD.id
        OR NEW.publication_generation - OLD.publication_generation NOT IN (0, 1)
        OR (NEW.active_index_id IS DISTINCT FROM OLD.active_index_id
            AND NEW.publication_generation = OLD.publication_generation) THEN
        RAISE EXCEPTION 'Invalid document identity or generation' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER guard_documents BEFORE INSERT OR UPDATE ON public.knowledge_documents
    FOR EACH ROW EXECUTE FUNCTION public.guard_knowledge_identity();
CREATE TRIGGER guard_revisions BEFORE UPDATE ON public.knowledge_revisions
    FOR EACH ROW EXECUTE FUNCTION public.guard_knowledge_identity();
CREATE TRIGGER guard_indexes BEFORE UPDATE ON public.knowledge_indexes
    FOR EACH ROW EXECUTE FUNCTION public.guard_knowledge_identity();

COMMIT;
