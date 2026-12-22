"""Controlled scenario adapters. Imports never acquire resources."""

from json import dumps
from uuid import UUID

from sqlalchemy import text

from tests import integrated_backend_demo as demo
from tests.integrated_backend_demo import require
from app.backend.authentication.postgres import PostgresBindingReader
from app.backend.authorization.postgres import PostgresSnapshotReader
from app.backend.services.alert_ingestion import AlertEvent
from app.vector_db.registry_publication import PublicationStatus
from app.vector_db.registry_retrieval import RetrievedChunk

GATES = (
    "SENTINEL_TEST_INTEGRATED_DEMO",
    "SENTINEL_TEST_PG17",
    "SENTINEL_TEST_KAFKA",
    "SENTINEL_TEST_MCP_STDIO",
)


def enabled(environment):
    return __debug__ and all(environment.get(flag) == "1" for flag in GATES)


class PublishedEvidence:
    """Accept only the exact newly published source, ahead of candidate generation."""

    def __init__(self, reader, vector, identity, target, publication):
        require(publication.status is PublicationStatus.PUBLISHED)
        require(publication.generation == 1)
        self.reader = reader
        self.vector = vector
        self.identity = identity
        self.target = target
        self.generation = publication.generation
        self.retrieved = 0

    async def search_text(self, query, limit):
        require(query == "fixture CRITICAL" and limit == 1)
        hits = await self.reader.search(self.vector, self.identity, limit=limit)
        target = self.target
        (part,) = target.prepared.chunks
        require(part.text == "Synthetic guidance-1")
        expected = RetrievedChunk(
            cosine_distance=0.0,
            document_id=target.document_id,
            display_name=target.prepared.source_name,
            publication_generation=self.generation,
            revision_id=target.revision_id,
            content_sha256=target.prepared.content_sha256,
            source_name=target.prepared.source_name,
            index_id=target.lease.index_id,
            config_sha256=target.config.fingerprint,
            ordinal=part.ordinal,
            page_number=part.page_number,
            start_offset=part.start,
            end_offset=part.end,
            content=part.text,
        )
        require(hits == (expected,))
        self.retrieved += len(hits)
        return hits


class ControlledHost(demo.Host):
    def __init__(self, key, event, alert_id, sessions):
        self.sessions = sessions
        self.grants = PostgresSnapshotReader(sessions)
        self.alert_reads = 0
        super().__init__(
            key,
            event,
            alert_id=alert_id,
            bindings=PostgresBindingReader(sessions),
            store=demo.ConversationStore(sessions),
            profile=demo.MCPExecutor(enabled=frozenset({demo.Tool.PROFILE})),
        )

    async def snapshot(self, identity, selection):
        self.grant_checks += 1
        return await self.grants(identity, selection)

    async def revoke(self):
        async with self.sessions.begin() as session:
            result = await session.execute(
                text("""UPDATE auth_patient_grants SET active=false
                    WHERE organization=:org AND principal=:principal AND patient=:patient AND active"""),
                dict(org=demo.ORG, principal=demo.AGENT, patient=demo.PATIENT),
            )
            require(result.rowcount == 1)

    async def verify_idle(self):
        async with self.sessions() as session:
            row = (
                await session.execute(
                    text("""SELECT completed_generation, lease_token, lease_expires_at
                        FROM agent_conversations WHERE id=:id AND active"""),
                    dict(id=UUID(self.handle)),
                )
            ).one()
            require(tuple(row) == (1, None, None))

    async def alerts(self, call):
        demo.check_alert_scope(call, self.event)
        async with self.sessions() as session:
            row = (
                await session.execute(
                    text("""SELECT a.event_id, a.patient_id, a.heart_rate, a.event_timestamp, a.status
                        FROM clinical_alerts a
                        JOIN auth_patient_owners o ON o.patient=a.patient_id AND o.active
                        WHERE o.organization=:org AND a.patient_id=:patient
                          AND a.id=:id AND a.event_id=:event
                          AND a.enrichment_status='PENDING' AND a.ai_advice IS NULL"""),
                    dict(
                        org=call.scope.organization,
                        patient=call.patient,
                        id=self.target.alert_id,
                        event=self.target.event_id,
                    ),
                )
            ).one()
        observed = AlertEvent(*row)
        require(observed == self.event)
        self.alert_reads += 1
        return demo.read_alert(call, observed)


async def ingest(topic, produce, sessions, rows, rejections, delivery, check_rejection):
    """Observe each committed prefix separately, through independent DB readers."""
    normal, reading = demo.readings()
    event = demo.validate_event(reading)
    require(event is not None)
    payload = dumps(reading).encode()
    malformed = b"{"
    topic.broker.verify()
    require(topic.offsets() == {0: 0})
    offsets = []
    async with delivery(topic, sessions) as committed:

        async def send(value):
            record = produce(value)
            require(record.topic == topic.name and record.partition == 0)
            require(record.offset == len(offsets))
            await committed({0: record.offset + 1})
            offsets.append(record.offset)
            return record

        await send(dumps(normal).encode())
        require(rows(0) == [] and not rejections())
        await send(payload)
        (original,) = rows(1)
        stored = AlertEvent(
            original["event_id"],
            original["patient_id"],
            original["heart_rate"],
            original["event_timestamp"],
            original["status"],
        )
        require(stored == event and original["enrichment_status"] == "PENDING")
        require(original["ai_advice"] is None and original["enrichment_attempts"] == 0)
        require(not rejections())
        await send(payload)
        require(rows(1) == [original] and not rejections())
        record = await send(malformed)
        rejected = check_rejection(rejections, record, "MALFORMED_JSON", malformed)

    offset = topic.offsets()
    alerts, failures = rows(1), rejections()
    require(offset == {0: len(offsets)} and alerts == [original])
    require(failures == [rejected])
    return (
        stored,
        original,
        rejected,
        dict(
            stage="kafka_persistence",
            records=len(offsets),
            committed_offset=offset[0],
            alerts=len(alerts),
            rejections=len(failures),
        ),
    )
