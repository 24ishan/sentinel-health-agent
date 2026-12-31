"""No Docker, broker or application database access."""

from unittest.mock import Mock

import pytest
from kafka import OffsetAndMetadata

from deploy import demo


def test_target_rejects_host_settings():
    env = dict(
        POSTGRES_HOST="demo-db",
        POSTGRES_PORT="5432",
        POSTGRES_DB="sentinel_demo",
        POSTGRES_USER_NAME="demo",
        POSTGRES_PASSWORD="0" * 32,
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        KAFKA_BOOTSTRAP_SERVERS=demo.BROKER,
        KAFKA_CONSUMER_TOPIC=demo.PARTITION.topic,
        PYTHON_DOTENV_DISABLED="1",
        DEMO_CLUSTER_ID="A" * 22,
    )
    demo.check_target(env)
    for key in env:
        with pytest.raises(RuntimeError):
            demo.check_target({**env, key: "other"})


def test_cluster_identity_and_advertised_address():
    admin = Mock()
    info = {"cluster_id": "demo", "brokers": [{"host": "demo-kafka", "port": 29092}]}
    admin.describe_cluster.return_value = info
    demo.check_cluster(admin, "demo")
    with pytest.raises(RuntimeError):
        demo.check_cluster(admin, "other")
    info["brokers"][0]["host"] = "localhost"
    with pytest.raises(RuntimeError):
        demo.check_cluster(admin, "demo")


@pytest.mark.parametrize(
    "topics,groups", [(["existing"], []), ([], [("other", "consumer")])]
)
def test_refuse_reuse_before_database(monkeypatch, topics, groups):
    initialize = Mock()
    monkeypatch.setattr(demo, "initialize_database", initialize)
    admin = Mock()
    admin.list_topics.return_value = topics
    admin.list_consumer_groups.return_value = groups
    with pytest.raises(RuntimeError):
        demo.initialize(admin)
    initialize.assert_not_called()
    admin.create_topics.assert_not_called()


@pytest.mark.parametrize(
    "start,end,saved", [(1, 1, None), (0, 1, None), (0, 0, 0), (0, 0, 20)]
)
def test_never_reset_existing_position(start, end, saved):
    consumer = Mock()
    consumer.beginning_offsets.return_value = {demo.PARTITION: start}
    consumer.end_offsets.return_value = {demo.PARTITION: end}
    consumer.committed.return_value = saved
    with pytest.raises(RuntimeError):
        demo.initialize_position(consumer)
    consumer.commit.assert_not_called()


@pytest.mark.parametrize("confirmed", [0, None, 1])
def test_fresh_offset_requires_readback(confirmed):
    consumer = Mock()
    consumer.beginning_offsets.return_value = consumer.end_offsets.return_value = {
        demo.PARTITION: 0
    }
    consumer.committed.side_effect = [None, confirmed]
    if confirmed == 0:
        demo.initialize_position(consumer)
    else:
        with pytest.raises(RuntimeError):
            demo.initialize_position(consumer)
    consumer.commit.assert_called_once_with(
        offsets={demo.PARTITION: OffsetAndMetadata(0, "", -1)}, timeout_ms=10000
    )


def test_assignment_requires_stable_owner():
    admin = Mock()
    group = Mock(state="Stable", members=[Mock()])
    admin.describe_consumer_groups.return_value = [group]
    partitions = group.members[0].member_assignment.partitions
    partitions.return_value = [demo.PARTITION]
    demo.check_assignment(admin)
    partitions.return_value = []
    with pytest.raises(RuntimeError):
        demo.check_assignment(admin)
    group.state = "PreparingRebalance"
    partitions.return_value = [demo.PARTITION]
    with pytest.raises(RuntimeError):
        demo.check_assignment(admin)


def test_topic_leader_wait(monkeypatch):
    admin = Mock()
    partition = {"partition": 0, "error_code": 0, "leader": 1}
    admin.describe_topics.side_effect = [
        [{"error_code": 3, "partitions": []}],
        [{"error_code": 0, "partitions": [partition]}],
    ]
    sleep = Mock()
    monkeypatch.setattr(demo.time, "sleep", sleep)
    demo.create_topic(admin)
    admin.create_topics.assert_called_once()
    sleep.assert_called_once()
