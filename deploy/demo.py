"""One-shot synthetic bootstrap and read-only group check for compose.demo.yaml."""

import argparse
import asyncio
import os
import re
import time
from contextlib import closing

from kafka import KafkaConsumer, OffsetAndMetadata, TopicPartition
from kafka.admin import KafkaAdminClient, NewTopic
from sqlalchemy import inspect, text

BROKER = "demo-kafka:29092"
PARTITION = TopicPartition("sentinel-demo-vitals", 0)
GROUP = "sentinel-alert-ingestion-v1"


def check_target(env):
    expected = {
        "POSTGRES_HOST": "demo-db",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "sentinel_demo",
        "POSTGRES_USER_NAME": "demo",
        "POSTGRES_CLINICAL_ALERTS_TABLE": "clinical_alerts",
        "KAFKA_BOOTSTRAP_SERVERS": BROKER,
        "KAFKA_CONSUMER_TOPIC": PARTITION.topic,
        "PYTHON_DOTENV_DISABLED": "1",
    }
    if (
        any(env.get(key) != value for key, value in expected.items())
        or not re.fullmatch("[0-9a-f]{32,64}", env.get("POSTGRES_PASSWORD", ""))
        or not re.fullmatch("[A-Za-z0-9_-]{22}", env.get("DEMO_CLUSTER_ID", ""))
    ):
        raise RuntimeError("Invalid demo target")


def check_cluster(admin, cluster_id):
    metadata = admin.describe_cluster()
    (broker,) = metadata["brokers"]
    if (
        metadata["cluster_id"] != cluster_id
        or f"{broker['host']}:{broker['port']}" != BROKER
    ):
        raise RuntimeError("Unexpected Kafka cluster or listener")


async def initialize_database():
    from app.backend.database import engine
    from app.backend.models import Base, Patient

    try:
        async with engine.begin() as conn:
            if await conn.run_sync(
                lambda c: inspect(c).get_table_names(schema="public")
            ):
                raise RuntimeError("Demo requires a fresh database")
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all, checkfirst=False)
            await conn.execute(
                Patient.__table__.insert().values(
                    id="PAT-DEMO0001", full_name="Synthetic Demo"
                )
            )
    finally:
        await engine.dispose()


def initialize_position(consumer):
    partitions = [PARTITION]
    zero = {PARTITION: 0}
    consumer.assign(partitions)
    if (
        consumer.beginning_offsets(partitions) != zero
        or consumer.end_offsets(partitions) != zero
        or consumer.committed(PARTITION, timeout_ms=20000) is not None
    ):
        raise RuntimeError("Expected an empty partition without a saved offset")
    consumer.commit(offsets={PARTITION: OffsetAndMetadata(0, "", -1)}, timeout_ms=10000)
    if consumer.committed(PARTITION, timeout_ms=10000) != 0:
        raise RuntimeError("Initial offset unconfirmed")


def create_topic(admin):
    admin.create_topics([NewTopic(PARTITION.topic, 1, 1)], timeout_ms=10000)
    deadline = time.monotonic() + 10
    while True:
        (info,) = admin.describe_topics([PARTITION.topic])
        if not info["error_code"] and info["partitions"]:
            (partition,) = info["partitions"]
            if partition["partition"] != 0:
                raise RuntimeError("Unexpected partition")
            if not partition["error_code"] and partition["leader"] == 1:
                return
        if time.monotonic() >= deadline:
            raise TimeoutError("Demo topic leader unavailable")
        time.sleep(0.1)


def initialize(admin):
    if admin.list_topics() or admin.list_consumer_groups():
        raise RuntimeError("Demo requires a fresh broker")
    asyncio.run(initialize_database())
    create_topic(admin)
    consumer = KafkaConsumer(
        bootstrap_servers=BROKER,
        group_id=GROUP,
        enable_auto_commit=False,
        auto_offset_reset="none",
        request_timeout_ms=30000,
    )
    try:
        initialize_position(consumer)
    finally:
        consumer.close(autocommit=False, timeout_ms=2000)


def check_assignment(admin):
    (group,) = admin.describe_consumer_groups([GROUP])
    if (
        group.state != "Stable"
        or len(group.members) != 1
        or group.members[0].member_assignment.partitions() != [PARTITION]
    ):
        raise RuntimeError("Demo assignment unavailable")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("initialize", "assignment"))
    args = parser.parse_args()
    check_target(os.environ)
    with closing(
        KafkaAdminClient(bootstrap_servers=BROKER, request_timeout_ms=15000)
    ) as admin:
        check_cluster(admin, os.environ["DEMO_CLUSTER_ID"])
        if args.action == "initialize":
            initialize(admin)
        else:
            check_assignment(admin)


if __name__ == "__main__":
    main()
