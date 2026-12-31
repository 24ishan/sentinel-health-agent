"""Synthetic data and test doubles only. No infrastructure."""

from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from deploy import restart_workload as load


@pytest.fixture
def records():
    with patch("dotenv.load_dotenv"), patch("logging.basicConfig"):
        return load.workload("offline")


def expected(values):
    from app.backend.services.alert_ingestion import InvalidEventError, validate_event

    alerts = {}
    rejected = []
    for i, value in enumerate(values):
        try:
            event = validate_event(json.loads(value))
        except InvalidEventError:
            rejected.append(
                (
                    load.PARTITION.topic,
                    0,
                    i,
                    "INVALID_EVENT",
                    sha256(value).hexdigest(),
                    None,
                )
            )
            continue
        if event:
            alerts[event.event_id] = (
                event.event_id,
                event.patient_id,
                event.heart_rate,
                event.status,
                event.event_timestamp,
                "PENDING",
                0,
                None,
            )
    return list(alerts.values()), rejected


def test_actual_validator_and_duplicate_bytes(records):
    assert len(records) == 100 and records == load.workload("offline")
    assert records != load.workload("other")
    assert records[40:45] == records[20:25]
    assert records[90:95] == records[25:30]
    assert len(set(records)) == 90
    for base in (0, 50):
        batch = records[base : base + 50]
        alerts, bad = expected(batch)
        assert len(alerts) == (20 if base == 0 else 25)
        assert sum(json.loads(v).get("status") == "NORMAL" for v in batch) == 20
        assert [r[2] for r in bad] == list(range(45, 50))
    for n in (0, 50, 100):
        alerts, bad = expected(records[:n])
        assert len(alerts) == 20 * (n // 50) and len(bad) == 5 * (n // 50)
        load.reconcile(records[:n], alerts, bad)


def test_reconciliation_refuses_missing_extra_changed_or_repeated(records):
    alerts, bad = expected(records)
    for wrong in (
        alerts[:-1],
        alerts + [alerts[0]],
        alerts[1:] + [alerts[1]],
        [(None, *a[1:]) for a in alerts],
    ):
        with pytest.raises(RuntimeError):
            load.reconcile(records, wrong, bad)
    for wrong in (
        bad[:-1],
        bad + [bad[0]],
        bad[1:] + [bad[1]],
        [(*r[:4], "wrong", None) for r in bad],
    ):
        with pytest.raises(RuntimeError):
            load.reconcile(records, alerts, wrong)


def producer(base, failure=None):
    result = Mock()

    def send(topic, key, partition, value):
        future = Mock()
        future.get.return_value = SimpleNamespace(
            topic=topic, partition=partition, offset=base + result.send.call_count - 1
        )
        if failure:
            future.get.side_effect = failure
        return future

    result.send.side_effect = send
    result.partitions_for.return_value = {0}
    return result


def broker(active, committed, end):
    admin, observer = Mock(), Mock()
    member = Mock()
    member.member_assignment.partitions.return_value = [load.PARTITION]
    admin.describe_consumer_groups.return_value = [
        SimpleNamespace(
            state="Stable" if active else "Empty", members=[member] if active else []
        )
    ]
    observer.committed.side_effect = committed
    observer.end_offsets.side_effect = [{load.PARTITION: n} for n in end]
    return admin, observer


@pytest.mark.parametrize(
    "action,active,commits,ends,db_lengths",
    [
        ("first", True, [0, 2, 50, 50], [0, 50], [0, 50]),
        ("second", False, [50, 50], [50, 100], [50, 50]),
        ("recover", False, [50, 51, 100, 100], [100, 100], [50, 100]),
        ("stopped", False, [100], [100], [100]),
    ],
)
def test_stage_contract(
    action, active, commits, ends, db_lengths, records, monkeypatch
):
    admin, observer = broker(active, commits, ends)
    if action == "recover":
        admin.describe_consumer_groups.side_effect = [
            admin.describe_consumer_groups.return_value,
            broker(True, [], [])[0].describe_consumer_groups.return_value,
        ]
    database = Mock()
    monkeypatch.setattr(load, "database", database)
    base = 0 if action == "first" else 50
    factory = Mock(return_value=producer(base))
    monkeypatch.setattr(load, "KafkaProducer", factory)
    load.run(action, admin, observer, records)
    assert [c.args[0] for c in database.call_args_list] == [
        records[:n] for n in db_lengths
    ]
    if action in ("first", "second"):
        assert factory.call_args.kwargs["retries"] == 0
        assert [
            c.kwargs["value"] for c in factory.return_value.send.call_args_list
        ] == records[base : base + 50]
        factory.return_value.close.assert_called_once()
    else:
        factory.assert_not_called()
    observer.commit.assert_not_called()


@pytest.mark.parametrize(
    "active,committed,end", [(True, 50, 50), (False, 49, 50), (False, 50, 51)]
)
def test_second_refuses_unexpected_group_or_offsets(active, committed, end, records):
    admin, observer = broker(active, [committed], [end])
    with (
        patch.object(load, "KafkaProducer") as factory,
        patch.object(load, "database"),
        pytest.raises(RuntimeError),
    ):
        load.run("second", admin, observer, records)
    factory.assert_not_called()


@pytest.mark.parametrize("failure", [None, TimeoutError()])
def test_wrong_ack_or_timeout_stops_immediately(failure, records):
    client = producer(1, failure)
    with pytest.raises((RuntimeError, TimeoutError)):
        load.publish(client, records[:50], 0)
    assert client.send.call_count == 1


@pytest.mark.parametrize("positions", [[None], [50, 49], [101]])
def test_drain_refuses_lost_regressed_or_excess_commit(positions):
    _, observer = broker(False, positions, [])
    with pytest.raises(RuntimeError):
        load.drain(observer, 50, 0)
