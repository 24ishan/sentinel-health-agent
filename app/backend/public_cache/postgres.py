"""SQLAlchemy Core definitions only. No engine, DDL execution or startup hooks."""

from collections.abc import Callable
from datetime import datetime

from pgvector.sqlalchemy import Vector as PgVector
from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    delete,
    func,
    literal,
    select,
    tuple_,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.vector_db.registry_contracts import VECTOR_DIMENSION
from app.vector_db.registry_staging import _float32

from .catalog import (
    LIMIT,
    Article,
    CacheError,
    Candidate,
    Entry,
    Profile,
    Question,
    Vector,
    utc_now,
)

metadata = MetaData(schema="sentinel_public_cache")
entries = Table(
    "faq",
    metadata,
    Column("namespace", String(32), primary_key=True),
    Column("revision", Integer, primary_key=True),
    Column("compatibility", String(64), primary_key=True),
    Column("variant", String(16), primary_key=True),
    Column("artifact", String(16), nullable=False),
    Column("created", DateTime(timezone=True), nullable=False),
    Column("expires", DateTime(timezone=True), nullable=False),
    Column("embedding", PgVector(VECTOR_DIMENSION), nullable=False),
    CheckConstraint("revision > 0"),
    CheckConstraint("namespace IN ('postcards-demo','postcards-preview')"),
    CheckConstraint("compatibility ~ '^[0-9a-f]{64}$'"),
    CheckConstraint("variant IN ('OPEN','SHOW','CLOSE','HIDE')"),
    CheckConstraint("artifact IN ('OPEN','CLOSE')"),
    CheckConstraint("expires > created AND expires <= created + interval '1 hour'"),
)
c = entries.c
Index("faq_expiry", c.namespace, c.expires)
_key = tuple(entries.primary_key.columns)
_projection = (*_key, c.artifact, c.created, c.expires)


def _fresh(profile):
    now = func.statement_timestamp()
    return (
        c.namespace == profile.namespace,
        c.revision == profile.revision,
        c.compatibility == profile.fingerprint,
        c.created <= now,
        c.expires > now,
    )


def _decode(profile, row):
    if (row["namespace"], row["revision"], row["compatibility"]) != (
        profile.namespace,
        profile.revision,
        profile.fingerprint,
    ):
        raise CacheError
    return Entry(
        profile,
        Question[row["variant"]],
        Article[row["artifact"]],
        row["created"],
        row["expires"],
    )


class PostgresCache:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        utc: Callable[[], datetime] = utc_now,
    ):
        self._utc = utc
        self._sessions = sessions

    async def _execute(self, statement):
        try:
            async with self._sessions.begin() as session:
                return await session.execute(statement)
        except (SQLAlchemyError, OSError):
            raise CacheError from None

    async def exact(self, profile: Profile, question: Question) -> Entry | None:
        if type(question) is not Question:
            raise ValueError("Expected approved variant")
        statement = select(*_projection).where(
            *_fresh(profile), c.variant == question.name
        )
        row = (await self._execute(statement)).mappings().one_or_none()
        try:
            return None if row is None else _decode(profile, row)
        except (KeyError, TypeError):
            raise CacheError from None

    async def nearest(self, profile: Profile, vector: Vector) -> tuple[Candidate, ...]:
        distance = c.embedding.cosine_distance(_float32(vector)).label("distance")
        statement = (
            select(*_projection, distance)
            .where(*_fresh(profile))
            .order_by(distance, c.variant)
            .limit(LIMIT)
        )
        rows = (await self._execute(statement)).mappings()
        try:
            return tuple(
                Candidate(_decode(profile, row), row["distance"]) for row in rows
            )
        except (KeyError, TypeError):
            raise CacheError from None

    async def put(self, profile: Profile, entry: Entry, vector: Vector) -> None:
        if type(entry) is not Entry or not entry.valid(profile, self._utc()):
            raise ValueError("Invalid public cache publication")
        # Immutable profile in the conflict key. A duplicate never extends a live TTL.
        values = (
            profile.namespace,
            profile.revision,
            profile.fingerprint,
            entry.question.name,
            entry.article.name,
            entry.created,
            entry.expires,
            _float32(vector),
        )
        now = func.statement_timestamp()
        source = select(
            *(
                literal(value, type_=column.type)
                for column, value in zip(entries.columns, values, strict=True)
            )
        ).where(now >= entry.created, now < entry.expires)
        write = insert(entries).from_select(list(entries.columns), source)
        await self._execute(
            write.on_conflict_do_update(
                index_elements=_key,
                set_={
                    name: write.excluded[name]
                    for name in ("artifact", "created", "expires", "embedding")
                },
                where=(c.expires <= now) & (c.created < write.excluded.created),
            )
        )

    async def purge_expired(self, profile: Profile) -> None:
        """One explicit maintenance batch across revisions of this namespace."""
        expired = c.expires <= func.statement_timestamp()
        batch = (
            select(*_key)
            .where(c.namespace == profile.namespace, expired)
            .order_by(c.expires, *_key)
            .limit(64)
        )
        await self._execute(delete(entries).where(expired, tuple_(*_key).in_(batch)))
