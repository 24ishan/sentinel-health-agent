"""Offline doubles only. Never request the infrastructure fixtures here."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import asdict, astuple, replace
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from tests import controlled_backend_demo as controlled
from tests import integrated_backend_demo as demo
from app.backend.orchestration.contracts import Invocation


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "integration"))
    return import_module("test_integrated_backend_demo_controlled")


def test_gate_requires_all_four_explicit_values():
    assert len(set(controlled.GATES)) == 4
    for values in product(("0", "1", None, "true"), repeat=4):
        flags = dict(zip(controlled.GATES, values, strict=True))
        assert controlled.enabled(flags) is (values == ("1",) * 4)
    assert not controlled.enabled({})


def test_preflight_requires_local_endpoint_and_both_images(harness):
    with patch.object(harness.pg, "docker") as docker:
        with pytest.raises(RuntimeError):
            harness.local_images({"DOCKER_HOST": "tcp://remote.invalid"})
        docker.assert_not_called()
        docker.return_value = "ssh://remote.invalid"
        with pytest.raises(RuntimeError):
            harness.local_images({})
        assert docker.call_count == 1
        docker.reset_mock()
        docker.side_effect = ["unix:///local.sock", "image-a", ""]
        with pytest.raises(RuntimeError):
            harness.local_images({})
        assert [call.args[-1] for call in docker.call_args_list[1:]] == [
            "pgvector/pgvector:pg17",
            "apache/kafka:3.7.1",
        ]
        assert all(call.args[1] == "inspect" for call in docker.call_args_list)


@pytest.mark.parametrize("fault", ["none", "offset", "replay", "rejection"])
def test_delivery_requires_each_commit_and_exact_persistence(harness, fault):
    events, rejected, sent, observed = [], [], [], []
    topic = SimpleNamespace(
        name="private-topic",
        broker=Mock(),
        offsets=lambda: {0: len(observed)},
    )

    def send(value):
        sent.append(value)
        return SimpleNamespace(
            topic=topic.name, partition=0, offset=len(sent) - 1 + (fault == "offset")
        )

    @asynccontextmanager
    async def delivery(selected, factory):
        assert selected is topic

        async def commit(expected):
            observed.append(expected)
            assert expected == {0: len(sent)}
            if len(sent) == 2:
                event = demo.validate_event(json.loads(sent[-1]))
                events.append(
                    dict(
                        asdict(event),
                        id=3,
                        enrichment_status="PENDING",
                        ai_advice=None,
                        enrichment_attempts=0,
                    )
                )
            elif len(sent) == 3 and fault == "replay":
                events[0] = dict(events[0], id=4)
            elif len(sent) == 4:
                rejected.append(
                    dict(
                        id=1,
                        rejected_at=datetime.now(timezone.utc),
                        source_topic=topic.name,
                        source_partition=0,
                        source_offset=3,
                        event_id=None,
                        error_code="MALFORMED_JSON",
                        payload_sha256=sha256(
                            b"x" if fault == "rejection" else sent[-1]
                        ).hexdigest(),
                    )
                )

        yield commit

    scenario = controlled.ingest(
        topic,
        send,
        object(),
        lambda n: events,
        lambda: rejected,
        delivery,
        harness.delivery.check_rejection,
    )
    if fault != "none":
        with pytest.raises((RuntimeError, AssertionError)):
            asyncio.run(scenario)
        return
    event, original, rejection, row = asyncio.run(scenario)
    assert original == events[0] and rejection == rejected[0]
    assert demo.validate_event(json.loads(sent[0])) is None
    assert event == demo.validate_event(json.loads(sent[1]))
    assert sent[1] == sent[2] and sent[3] == b"{"
    assert row == dict(
        stage="kafka_persistence", records=4, committed_offset=4, alerts=1, rejections=1
    )


def test_synthetic_pdf_publication_and_exact_provenance(harness, tmp_path):
    registry = harness.registry
    source = registry.source.__wrapped__(tmp_path)

    def stage(item, vectors):
        prepared = registry.prepare_pdf(item.source, item.config.preparation)
        seen.append(vectors)
        return SimpleNamespace(
            document_id=item.document_id,
            revision_id=uuid4(),
            prepared=prepared,
            config=item.config,
            lease=SimpleNamespace(index_id=uuid4()),
        )

    seen = []
    published = SimpleNamespace(
        status=controlled.PublicationStatus.PUBLISHED, generation=1
    )
    reader = AsyncMock()
    with (
        patch.object(registry, "RegistryPublication") as publisher,
        patch.object(registry, "RegistryRetrieval", return_value=reader),
    ):
        publisher.return_value.publish = AsyncMock(return_value=published)
        search, count = harness.publish_knowledge(
            source, stage, (asyncio.run, object())
        )
    assert count == 2 and seen == [(registry.ORTHOGONAL,), (registry.QUERY,)]
    assert not list(tmp_path.iterdir())
    target = search.target
    content = "Synthetic guidance-1"
    hit = controlled.RetrievedChunk(
        0.0,
        target.document_id,
        "Synthetic guidance.pdf",
        1,
        target.revision_id,
        target.prepared.content_sha256,
        "Synthetic guidance.pdf",
        target.lease.index_id,
        target.config.fingerprint,
        0,
        1,
        0,
        len(content),
        content,
    )
    event, _ = demo.sample_alert()
    reader.search.return_value = (hit,)
    assert asyncio.run(demo.generate(event, search)).advice.endswith(content)
    reader.search.assert_awaited_once_with(registry.QUERY, registry.IDENTITY, limit=1)
    for hits in (
        (),
        (hit, hit),
        (replace(hit, content="fabricated"),),
        (replace(hit, publication_generation=2),),
        (replace(hit, index_id=uuid4()),),
    ):
        reader.search.return_value = hits
        with (
            patch.object(demo, "GeneratedAdvice") as generate,
            pytest.raises(RuntimeError),
        ):
            asyncio.run(demo.generate(event, search))
        generate.assert_not_called()
    assert search.retrieved == 1


def test_controlled_host_adapters_reuse_the_offline_schedule():
    key = demo.rsa.generate_private_key(public_exponent=65537, key_size=2048)
    event, _ = demo.sample_alert()
    offline = demo.Host(key, event)

    async def execute(statement, params):
        sql = str(statement)
        if "UPDATE auth_patient_grants" in sql:
            assert params == dict(
                org=demo.ORG, principal=demo.AGENT, patient=demo.PATIENT
            )
            await offline.revoke()
            return SimpleNamespace(rowcount=1)
        if "agent_conversations" in sql:
            assert str(params["id"]) == host.handle
            return SimpleNamespace(one=lambda: (1, None, None))
        assert "auth_patient_owners" in sql and "ai_advice IS NULL" in sql
        assert params == dict(
            org=demo.ORG, patient=demo.PATIENT, id=19, event=event.event_id
        )
        return SimpleNamespace(one=lambda: astuple(event))

    @asynccontextmanager
    async def sessions():
        yield SimpleNamespace(execute=execute)

    sessions.begin = sessions
    with (
        patch.object(
            controlled, "PostgresSnapshotReader", return_value=offline.snapshot
        ),
        patch.object(controlled, "PostgresBindingReader", return_value=demo.binding),
        patch.object(demo, "ConversationStore", return_value=offline.store),
        patch.object(demo, "MCPExecutor", return_value=offline.profile) as executor,
        patch("app.backend.orchestration.mcp_adapter.stdio_client") as stdio,
    ):
        host = controlled.ControlledHost(key, event, 19, sessions)
        stages = []
        with demo.tracing_context(enabled=False):
            asyncio.run(demo.exercise_host(stages, host, key, demo.Guidelines()))
        executor.assert_called_once_with(enabled=frozenset({demo.Tool.PROFILE}))
        stdio.assert_not_called()
    assert (host.alert_reads, host.grant_checks) == (3, 11)
    assert not offline.granted
    assert stages == asyncio.run(demo.run_offline())["stages"][1:]


def test_alert_reader_checks_scope_before_sql_and_exact_event_afterwards():
    event, _ = demo.sample_alert()
    execute = AsyncMock(
        return_value=SimpleNamespace(
            one=lambda: astuple(replace(event, event_id=uuid4()))
        )
    )

    @asynccontextmanager
    async def sessions():
        yield SimpleNamespace(execute=execute)

    key = demo.rsa.generate_private_key(public_exponent=65537, key_size=2048)
    host = controlled.ControlledHost(key, event, 19, sessions)
    scope = demo.Scope(
        organization=demo.ORG,
        patient=demo.PATIENT,
        principal=demo.AGENT,
        permissions=demo.PERMISSIONS,
    )
    wrong = scope.model_copy(update={"organization": "unassigned"})
    with pytest.raises(RuntimeError):
        asyncio.run(host.alerts(Invocation(demo.Tool.ALERTS, wrong, 1)))
    execute.assert_not_awaited()
    with pytest.raises(RuntimeError):
        asyncio.run(host.alerts(Invocation(demo.Tool.ALERTS, scope, 1)))
    execute.assert_awaited_once()
    assert host.alert_reads == 0


@pytest.mark.parametrize("failure", ["call", "teardown", "session", "unrelated", None])
def test_report_requires_passed_call_and_owned_cleanup(harness, failure):
    manager = pytest.PytestPluginManager()
    reporter = SimpleNamespace(write_line=Mock())
    manager.register(reporter, "terminalreporter")
    session = SimpleNamespace(
        testsfailed=0,
        config=SimpleNamespace(
            rootpath=Path.cwd(),
            pluginmanager=manager,
        ),
    )
    manager.register(harness.AfterCleanup("owned", [{"stage": "resource_checks"}]))
    for phase in ("call", "teardown"):
        nodeid = "other" if failure == "unrelated" and phase == "teardown" else "owned"
        manager.hook.pytest_runtest_logreport(
            report=SimpleNamespace(
                when=phase,
                nodeid=nodeid,
                passed=failure != phase,
            )
        )
    with patch.object(harness, "NamedTemporaryFile") as output:
        manager.hook.pytest_sessionfinish(
            session=session, exitstatus=int(failure == "session")
        )
    if failure:
        output.assert_not_called()
        reporter.write_line.assert_not_called()
    else:
        output.assert_called_once()
        file = output.return_value.__enter__.return_value
        data = json.loads("".join(call.args[0] for call in file.write.call_args_list))
        assert data == dict(
            mode="controlled",
            complete=True,
            stages=[
                dict(stage="resource_checks"),
                dict(stage="cleanup", result="verified"),
            ],
        )
