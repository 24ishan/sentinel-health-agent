"""PostgreSQL knowledge registry, deliberately independent of application Base."""

from datetime import datetime
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    DDL,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.vector_db.registry_contracts import VECTOR_DIMENSION, IndexStatus


class RegistryBase(DeclarativeBase):
    metadata = MetaData(schema="public")


class KnowledgeDocument(RegistryBase):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        CheckConstraint("display_name ~ '[^[:space:]]'", name="ck_documents_name"),
        CheckConstraint("publication_generation >= 0", name="ck_documents_generation"),
        # Add after the indexes table exists to break the ownership cycle.
        ForeignKeyConstraint(
            ["id", "active_index_id"],
            ["public.knowledge_indexes.document_id", "public.knowledge_indexes.id"],
            name="fk_documents_active_index",
            use_alter=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    active_index_id: Mapped[UUID | None]
    publication_generation: Mapped[int] = mapped_column(
        BigInteger, server_default=text("0")
    )


class KnowledgeRevision(RegistryBase):
    __tablename__ = "knowledge_revisions"
    __table_args__ = (
        UniqueConstraint("document_id", "content_sha256", name="uq_revisions_content"),
        UniqueConstraint("document_id", "id", name="uq_revisions_owner"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_revisions_hash"),
        CheckConstraint(
            "source_name ~ '[^[:space:]]' AND strpos(source_name, '/') = 0 AND strpos(source_name, chr(92)) = 0",
            name="ck_revisions_source",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("public.knowledge_documents.id", name="fk_revisions_document")
    )
    content_sha256: Mapped[str] = mapped_column(String(64))
    source_name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class KnowledgeIndex(RegistryBase):
    __tablename__ = "knowledge_indexes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "revision_id"],
            ["public.knowledge_revisions.document_id", "public.knowledge_revisions.id"],
            name="fk_indexes_revision",
        ),
        UniqueConstraint("document_id", "id", name="uq_indexes_owner"),
        UniqueConstraint("revision_id", "config_sha256", name="uq_indexes_config"),
        CheckConstraint(
            "config_sha256 = encode(sha256(convert_to(configuration, 'UTF8')), 'hex')",
            name="ck_indexes_hash",
        ),
        CheckConstraint(
            "(configuration::jsonb -> 'dimension') IS NOT DISTINCT FROM '768'::jsonb",
            name="ck_indexes_dimension",
        ),
        CheckConstraint(
            "configuration::jsonb ?& ARRAY['parser_name', 'parser_version', "
            "'embedding_provider', 'model_name', 'model_sha256'] AND "
            "((configuration::jsonb -> 'preparation') ?& "
            "ARRAY['version', 'chunk_size', 'chunk_overlap']) IS TRUE AND "
            "(configuration::jsonb ->> 'model_sha256' ~ '^[0-9a-f]{64}$') IS TRUE",
            name="ck_indexes_config_fields",
        ),
        CheckConstraint(
            "expected_chunks > 0 AND expected_pages > 0", name="ck_indexes_counts"
        ),
        CheckConstraint("attempts > 0", name="ck_indexes_attempts"),
        CheckConstraint("captured_generation >= 0", name="ck_indexes_generation"),
        CheckConstraint(
            "(status IN ('RESERVED', 'STAGING') AND ownership_token IS NOT NULL "
            "AND lease_expires_at IS NOT NULL) OR "
            "(status IN ('READY', 'FAILED') AND ownership_token IS NULL "
            "AND lease_expires_at IS NULL)",
            name="ck_indexes_ownership",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID]
    revision_id: Mapped[UUID]
    # Keep the exact canonical text hashed by IndexConfiguration.
    configuration: Mapped[str] = mapped_column(Text)
    config_sha256: Mapped[str] = mapped_column(String(64))
    expected_chunks: Mapped[int]
    expected_pages: Mapped[int]
    status: Mapped[IndexStatus] = mapped_column(
        Enum(
            IndexStatus,
            native_enum=False,
            create_constraint=True,
            name="ck_indexes_status",
        )
    )
    attempts: Mapped[int] = mapped_column(server_default=text("1"))
    ownership_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    captured_generation: Mapped[int] = mapped_column(BigInteger)


class KnowledgeChunk(RegistryBase):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        CheckConstraint("ordinal >= 0 AND page_number > 0", name="ck_chunks_position"),
        CheckConstraint(
            "start_offset >= 0 AND end_offset > start_offset "
            "AND end_offset - start_offset = char_length(content) "
            "AND content ~ '[^[:space:]]'",
            name="ck_chunks_offsets",
        ),
    )

    index_id: Mapped[UUID] = mapped_column(
        ForeignKey("public.knowledge_indexes.id", name="fk_chunks_index"),
        primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(primary_key=True)
    page_number: Mapped[int]
    start_offset: Mapped[int]
    end_offset: Mapped[int]
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(VECTOR_DIMENSION))


# CHECK constraints cannot compare old and new rows. These guards reject invalid
# writes, but do not select a version, advance a generation or acquire ownership.
_GUARD = """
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
$$
"""
event.listen(KnowledgeDocument.__table__, "after_create", DDL(_GUARD))
event.listen(
    KnowledgeDocument.__table__,
    "after_create",
    DDL(
        "CREATE TRIGGER guard_documents BEFORE INSERT OR UPDATE ON public.knowledge_documents "
        "FOR EACH ROW EXECUTE FUNCTION public.guard_knowledge_identity()"
    ),
)
event.listen(
    KnowledgeRevision.__table__,
    "after_create",
    DDL(
        "CREATE TRIGGER guard_revisions BEFORE UPDATE ON public.knowledge_revisions "
        "FOR EACH ROW EXECUTE FUNCTION public.guard_knowledge_identity()"
    ),
)
event.listen(
    KnowledgeIndex.__table__,
    "after_create",
    DDL(
        "CREATE TRIGGER guard_indexes BEFORE UPDATE ON public.knowledge_indexes "
        "FOR EACH ROW EXECUTE FUNCTION public.guard_knowledge_identity()"
    ),
)
event.listen(
    KnowledgeDocument.__table__,
    "after_drop",
    DDL("DROP FUNCTION public.guard_knowledge_identity()"),
)
