"""One publication snapshot for exact dense and full-text registry retrieval."""

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import and_, bindparam, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.vector_db.registry_ingestion import EmbeddingIdentity
from app.vector_db.registry_retrieval import (
    RetrievedChunk,
    _eligible_chunks,
    _validate_identity,
    _validate_query,
)
from app.vector_db.registry_staging import _float32

_DEPTH = 32
_RRF_K = 60


@dataclass(frozen=True, slots=True)
class HybridHit:
    chunk: RetrievedChunk
    fusion_score: float
    dense_rank: int | None
    lexical_rank: int | None


def _hit(*, fusion_score, dense_rank, lexical_rank, **chunk) -> HybridHit:
    return HybridHit(RetrievedChunk(**chunk), fusion_score, dense_rank, lexical_rank)


def _ranked(eligible, name, metric, *, match=None):
    c = eligible.c
    order = (metric, c.document_id, c.index_id, c.ordinal)
    rank = func.row_number().over(order_by=order).label(f"{name}_rank")
    candidates = select(c.index_id, c.ordinal, rank)
    if match is not None:
        candidates = candidates.where(match)
    return candidates.order_by(*order).limit(_DEPTH).cte(name)


def _contribution(rank):
    return func.coalesce(1.0 / (_RRF_K + rank), 0.0)


def _hybrid_statement(query, vector, identity, limit):
    eligible = _eligible_chunks(vector, identity).cte("eligible")
    c = eligible.c
    dense = _ranked(eligible, "dense", c.cosine_distance.asc())
    config = literal_column("'pg_catalog.simple'::regconfig")
    text = func.to_tsvector(config, c.content)
    terms = func.plainto_tsquery(config, bindparam("query_text", query))
    lexical = _ranked(
        eligible,
        "lexical",
        func.ts_rank_cd(text, terms).desc(),
        match=text.bool_op("@@")(terms),
    )

    d, lex = dense.c, lexical.c
    candidates = dense.join(
        lexical, and_(d.index_id == lex.index_id, d.ordinal == lex.ordinal), full=True
    )
    score = (_contribution(d.dense_rank) + _contribution(lex.lexical_rank)).label(
        "fusion_score"
    )
    # Even a lexical-only candidate has an exact distance in the shared population.
    return (
        select(eligible, score, d.dense_rank, lex.lexical_rank)
        .select_from(
            candidates.join(
                eligible,
                and_(
                    c.index_id == func.coalesce(d.index_id, lex.index_id),
                    c.ordinal == func.coalesce(d.ordinal, lex.ordinal),
                ),
            )
        )
        .order_by(score.desc(), c.document_id, c.index_id, c.ordinal)
        .limit(limit)
    )


class RegistryHybridRetrieval:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def search(
        self,
        query: str,
        query_vector: Iterable[float],
        identity: EmbeddingIdentity,
        limit: int = 5,
    ) -> tuple[HybridHit, ...]:
        """The caller supplies the raw text and asserts its vector and identity."""
        _validate_query(query, limit)
        _validate_identity(identity)
        statement = _hybrid_statement(query, _float32(query_vector), identity, limit)
        async with self._sessions() as session:
            result = await session.execute(statement)
            return tuple(_hit(**row) for row in result.mappings())
