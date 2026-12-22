"""One explicitly authorized, isolated test. No report until teardown succeeds."""

import asyncio
import json
import os
from tempfile import NamedTemporaryFile

import pytest
from langsmith import tracing_context
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests import integrated_backend_demo as demo
from tests.controlled_backend_demo import (
    ControlledHost,
    PublishedEvidence,
    enabled,
    ingest,
    require,
)
from app.vector_db.registry_publication import PublicationStatus
import agent_stdio_support
import kafka_test_support as kafka
import test_agent_conversations_postgres as conversations
import test_alert_migration as pg
import test_authorization_postgres as grants
import test_identity_bindings_postgres as bindings
import test_kafka_delivery_integration as delivery
import test_registry_retrieval_postgres as registry

pytestmark = pytest.mark.skipif(
    not enabled(os.environ), reason="Requires all four integrated demonstration gates"
)

server = delivery.server
models = delivery.models
database = kafka.database
rows = delivery.rows
rejections = delivery.rejections
broker = kafka.broker
topic = kafka.topic
produce = kafka.produce
children = agent_stdio_support.track_children
registry_db = registry.database
source = registry.source
stage = registry.stage


def local_images(environment):
    # Both the selected context and any explicit host must be local.
    override = environment.get("DOCKER_HOST")
    require(not override or override.startswith("unix:///"))
    endpoint = pg.docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    require(endpoint.startswith("unix:///"))
    for image in (pg.IMAGE, kafka.IMAGE):
        require(pg.docker("image", "inspect", "--format", "{{.Id}}", image))


@pytest.fixture(scope="module", autouse=True)
def dedicated_run(request):
    # Check again before module-scoped infrastructure, including on reused imports.
    if not enabled(os.environ) or request.session.testscollected != 1:
        pytest.skip("Requires a dedicated single-test run with all four gates")
    local_images(os.environ)


@pytest.fixture
def sessions(server, registry_db):
    # registry.stage expects a runner and a factory. Its usual database fixture
    # name is already used by the Kafka observers, so bind the second DB here.
    engine = server.engine(registry_db)
    with asyncio.Runner() as runner:
        try:
            yield runner.run, async_sessionmaker(engine)
        finally:
            outstanding = engine.pool.checkedout()
            runner.run(engine.dispose())
            require(outstanding == 0)


def seed(conn):
    require(conn.autocommit)
    for ddl in (conversations.DDL, grants.DDL, bindings.DDL):
        conn.execute(ddl)
    conn.execute(
        "INSERT INTO patients(id, full_name) VALUES (%s, %s)",
        (demo.PATIENT, "River Example"),
    )
    conn.execute("INSERT INTO auth_organizations VALUES (%s, true)", (demo.ORG,))
    for subject, principal in (("actor-a", demo.AGENT), ("actor-b", demo.REVIEWER)):
        conn.execute("INSERT INTO auth_identities VALUES (%s, true)", (principal,))
        conn.execute(
            "INSERT INTO auth_identity_bindings VALUES (%s,%s,%s,true)",
            (demo.tokens.ISSUER, subject, principal),
        )
    conn.execute(
        "INSERT INTO auth_memberships VALUES (%s,%s,'demo',true)",
        (demo.ORG, demo.AGENT),
    )
    conn.execute(
        "INSERT INTO auth_patient_owners VALUES (%s,%s,true)", (demo.PATIENT, demo.ORG)
    )
    conn.execute(
        "INSERT INTO auth_patient_grants VALUES (%s,%s,%s,true)",
        (demo.ORG, demo.AGENT, demo.PATIENT),
    )


def publish_knowledge(source, stage, sessions):
    run, factory = sessions
    publisher = registry.RegistryPublication(factory)
    published = []
    for label, vector in (
        ("Distractor", registry.ORTHOGONAL),
        ("Synthetic guidance", registry.QUERY),
    ):
        item = source(label)
        try:
            target = stage(item, vectors=(vector,))
            result = run(publisher.publish(target))
            require(result.status is PublicationStatus.PUBLISHED)
            published.append(target.document_id)
        finally:
            item.source.path.unlink()
    require(len(set(published)) == 2)
    return PublishedEvidence(
        registry.RegistryRetrieval(factory),
        registry.QUERY,
        registry.IDENTITY,
        target,
        result,
    ), len(published)


class AfterCleanup:
    """Observe this test's real pytest reports, including all fixture finalizers."""

    def __init__(self, nodeid, stages):
        self.nodeid = nodeid
        self.stages = stages
        self.passed = set()

    def pytest_runtest_logreport(self, report):
        if report.nodeid == self.nodeid and report.passed:
            self.passed.add(report.when)

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus or session.testsfailed or self.passed != {"call", "teardown"}:
            return
        data = dict(
            mode="controlled",
            complete=True,
            stages=[*self.stages, dict(stage="cleanup", result="verified")],
        )
        with NamedTemporaryFile(
            mode="w",
            dir=session.config.rootpath.parent,
            prefix="sentinel-controlled-",
            suffix=".json",
            encoding="utf-8",
            delete=False,
        ) as output:
            json.dump(data, output, indent=2)
            output.write("\n")
        session.config.pluginmanager.get_plugin("terminalreporter").write_line(
            f"Controlled report saved to {output.name}"
        )


def test_integrated_backend(
    request,
    server,
    database,
    registry_db,
    sessions,
    source,
    stage,
    topic,
    produce,
    rows,
    rejections,
    children,
):
    require(enabled(os.environ) and database != registry_db)
    with server.connect(database) as conn:
        seed(conn)
    search, publications = publish_knowledge(source, stage, sessions)
    stages = []

    async def scenario():
        engine = server.engine(database)
        try:
            async with asyncio.timeout(120):
                factory = async_sessionmaker(engine)
                event, original, rejected, counts = await ingest(
                    topic,
                    produce,
                    factory,
                    rows,
                    rejections,
                    kafka.delivery,
                    delivery.check_rejection,
                )
                stages.append(counts)
                key = demo.rsa.generate_private_key(
                    public_exponent=65537, key_size=2048
                )
                host = ControlledHost(key, event, original["id"], factory)
                # Runner already captured its context during registry setup.
                with tracing_context(enabled=False):
                    await demo.exercise_host(stages, host, key, search)
                require(search.retrieved == 1 and host.alert_reads == 3)
                require(host.grant_checks == 11)
                require(len(children) == 1 and children[0].returncode == 0)
                require(rows(1) == [original] and rejections() == [rejected])
                require(topic.offsets() == {0: counts["committed_offset"]})
                require(engine.pool.checkedout() == 0)
                stages.append(
                    dict(
                        stage="resource_checks",
                        published=publications,
                        retrieved=search.retrieved,
                        mcp_children=len(children),
                        alert_reads=host.alert_reads,
                        grant_checks=host.grant_checks,
                    )
                )
        finally:
            await engine.dispose()

    sessions[0](scenario())
    require(len(stages) == 20)
    request.config.pluginmanager.register(AfterCleanup(request.node.nodeid, stages))
