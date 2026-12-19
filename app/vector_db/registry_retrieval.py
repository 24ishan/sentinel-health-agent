"""Standalone dense retrieval over the active registry publication snapshot."""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import and_, bindparam, cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.vector_db.registry_contracts import (
    VECTOR_DIMENSION,
    IndexStatus,
    _validate_sha256,
)
from app.vector_db.registry_ingestion import EmbeddingIdentity
from app.vector_db.registry_models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeRevision,
)
from app.vector_db.registry_staging import _float32


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    cosine_distance: float
    document_id: UUID
    display_name: str
    publication_generation: int
    revision_id: UUID
    content_sha256: str
    source_name: str
    index_id: UUID
    config_sha256: str
    ordinal: int
    page_number: int
    start_offset: int
    end_offset: int
    content: str


def _validate_identity(identity: EmbeddingIdentity) -> None:
    if not isinstance(identity, EmbeddingIdentity):
        raise TypeError("Expected an EmbeddingIdentity")
    for value in (identity.provider, identity.model_name):
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("Expected a nonblank provider and model name")
        value.encode("utf-8")
    _validate_sha256(identity.model_sha256)
    if type(identity.dimension) is not int or identity.dimension != VECTOR_DIMENSION:
        raise ValueError("Only 768-dimensional embeddings are supported")


def _validate_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("Expected an integer limit from 1 to 32")


def _validate_query(query: str, limit: int) -> None:
    if (
        not isinstance(query, str)
        or len(query) > 4096
        or not query.strip()
        or "\x00" in query
    ):
        raise ValueError("Expected 1–4096 characters of nonblank query text")
    query.encode("utf-8")
    _validate_limit(limit)


def _eligible_chunks(vector: tuple[float, ...], identity: EmbeddingIdentity):
    doc, index = KnowledgeDocument, KnowledgeIndex
    revision, chunk = KnowledgeRevision, KnowledgeChunk
    # Normalize both operands before pgvector's float32 cosine accumulation.
    # The explicit cast selects the vector overload of l2_normalize.
    vector_type = Vector(VECTOR_DIMENSION)
    query = bindparam("query_vector", vector, type_=vector_type)
    stored = func.l2_normalize(chunk.embedding, type_=vector_type)
    supplied = func.l2_normalize(cast(query, vector_type), type_=vector_type)
    distance = stored.cosine_distance(supplied).label("cosine_distance")
    # Both schemas enforce ck_indexes_dimension via configuration::jsonb
    # on every write. Use JSONB equality to retain scalar types.
    config = cast(index.configuration, JSONB)
    fields = {
        "embedding_provider": identity.provider,
        "model_name": identity.model_name,
        "model_sha256": identity.model_sha256,
        "dimension": identity.dimension,
    }
    return (
        select(
            distance,
            doc.id.label("document_id"),
            doc.display_name,
            doc.publication_generation,
            revision.id.label("revision_id"),
            revision.content_sha256,
            revision.source_name,
            index.id.label("index_id"),
            index.config_sha256,
            chunk.ordinal,
            chunk.page_number,
            chunk.start_offset,
            chunk.end_offset,
            chunk.content,
        )
        .select_from(doc)
        .join(
            index,
            and_(index.id == doc.active_index_id, index.document_id == doc.id),
        )
        .join(
            revision,
            and_(revision.id == index.revision_id, revision.document_id == doc.id),
        )
        .join(chunk, chunk.index_id == index.id)
        .where(
            index.status == IndexStatus.READY,
            *(
                config[key] == bindparam(key, value, type_=JSONB)
                for key, value in fields.items()
            ),
        )
    )


class RegistryRetrieval:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def search(
        self,
        query_vector: Iterable[float],
        identity: EmbeddingIdentity,
        limit: int = 5,
    ) -> tuple[RetrievedChunk, ...]:
        """The caller asserts vector identity. Lower distance means closer vectors."""
        _validate_limit(limit)
        _validate_identity(identity)
        vector = _float32(query_vector)
        statement = _eligible_chunks(vector, identity)
        statement = statement.order_by(
            statement.selected_columns.cosine_distance.asc(),
            KnowledgeDocument.id,
            KnowledgeIndex.id,
            KnowledgeChunk.ordinal,
        ).limit(limit)
        async with self._sessions() as session:
            result = await session.execute(statement)
            return tuple(RetrievedChunk(**row) for row in result.mappings())
