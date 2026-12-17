"""Disposable, opt-in Kafka infrastructure for the real delivery tests."""

import asyncio
import base64
import json
import os
import socket
import subprocess
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from uuid import uuid4

import pytest
from kafka import KafkaConsumer, KafkaProducer, OffsetAndMetadata, TopicPartition
from kafka.admin import KafkaAdminClient, NewTopic
from kafka.errors import KafkaError, NoBrokersAvailable
from sqlalchemy.ext.asyncio import async_sessionmaker
import test_alert_migration as pg
from test_rejection_postgres import MIGRATION_002

GROUP = "sentinel-alert-ingestion-v1"
HOST = "127.0.0.1"
IMAGE = "apache/kafka:3.7.1"
DATA = "/var/lib/kafka/data"
# Cover all VOLUME declarations in the Apache image, including empty config dirs.
TMPFS = {
    DATA: "rw,size=512m,mode=1777",
    "/etc/kafka/secrets": "rw,size=1m,mode=1777",
    "/mnt/shared/config": "rw,size=1m,mode=1777",
}
marks = [
    pg.pytestmark,
    pytest.mark.skipif(
        os.getenv("SENTINEL_TEST_KAFKA") != "1",
        reason="Set SENTINEL_TEST_KAFKA=1 to run disposable Kafka tests",
    ),
]


def free_port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


@contextmanager
def container(port, cluster):
    token = uuid4().hex
    name = "sentinel-kafka-" + token
    label = "sentinel.kafka-test=" + token
    query = (
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        "label=" + label,
        "--filter",
        f"name=^/{name}$",
    )
    config = {
        "CLUSTER_ID": cluster,
        "KAFKA_NODE_ID": "1",
        "KAFKA_PROCESS_ROLES": "broker,controller",
        "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@localhost:9093",
        "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
        "KAFKA_INTER_BROKER_LISTENER_NAME": "INTERNAL",
        "KAFKA_LISTENERS": "INTERNAL://localhost:29092,CONTROLLER://localhost:9093,EXTERNAL://0.0.0.0:9092",
        "KAFKA_ADVERTISED_LISTENERS": f"INTERNAL://localhost:29092,EXTERNAL://{HOST}:{port}",
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "INTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT,EXTERNAL:PLAINTEXT",
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
        "KAFKA_OFFSETS_TOPIC_NUM_PARTITIONS": "1",
        "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
        "KAFKA_DEFAULT_REPLICATION_FACTOR": "1",
        "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
        "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
        "KAFKA_LOG_DIRS": DATA,
    }
    cid = None
    try:
        cid = pg.docker(
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--label",
            label,
            "--publish",
            f"{HOST}:{port}:9092",
            *(f"--tmpfs={path}:{opts}" for path, opts in TMPFS.items()),
            *(f"--env={key}={value}" for key, value in config.items()),
            IMAGE,
        )
        if not cid or pg.docker(*query) != cid:
            raise RuntimeError("Kafka container ownership mismatch")
        mounts = json.loads(pg.docker("inspect", "--format", "{{json .Mounts}}", cid))
        tmpfs = json.loads(
            pg.docker("inspect", "--format", "{{json .HostConfig.Tmpfs}}", cid)
        )
        if tmpfs != TMPFS or any(
            m["Type"] != "tmpfs" or m["Destination"] not in TMPFS for m in mounts
        ):
            raise RuntimeError("Unexpected Kafka storage")
        if pg.docker("port", cid) != f"9092/tcp -> {HOST}:{port}":
            raise RuntimeError("Unexpected Kafka port mapping")
        yield cid
    finally:
        owned = pg.docker(*query)
        if owned:
            if len(owned.splitlines()) != 1 or (cid and owned != cid):
                raise RuntimeError("Cannot verify Kafka container for cleanup")
            pg.docker("rm", "--force", owned)
        assert not pg.docker(*query), "Disposable Kafka still exists"
        print(f"Verified cleanup of {name} and tmpfs")


def wait_ready(cid, endpoint):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if pg.docker("inspect", "--format", "{{.State.Running}}", cid) != "true":
            raise RuntimeError("Kafka exited during startup")
        try:
            return KafkaAdminClient(bootstrap_servers=endpoint, request_timeout_ms=5000)
        except NoBrokersAvailable:
            time.sleep(0.25)
    raise TimeoutError("Kafka did not become ready")


@dataclass(frozen=True)
class Broker:
    endpoint: str
    cluster: str
    admin: KafkaAdminClient

    def verify(self):
        metadata = self.admin.describe_cluster()
        (broker,) = metadata["brokers"]
        if (
            metadata["cluster_id"] != self.cluster
            or f"{broker['host']}:{broker['port']}" != self.endpoint
        ):
            raise RuntimeError("Unexpected Kafka cluster or advertised listener")


@pytest.fixture(scope="module")
def broker():
    for attempt in range(3):
        port = free_port()
        if port < 1024 or port in (5432, 8080, 9092):
            continue
        cluster = base64.urlsafe_b64encode(uuid4().bytes).decode().rstrip("=")
        endpoint = f"{HOST}:{port}"
        try:
            with container(port, cluster) as cid:
                admin = wait_ready(cid, endpoint)
                try:
                    instance = Broker(endpoint, cluster, admin)
                    instance.verify()
                    print(f"Verified disposable Kafka cluster at {endpoint}")
                    yield instance
                    return
                finally:
                    admin.close()
        except subprocess.CalledProcessError as exc:
            if attempt == 2 or not any(
                msg in (exc.stderr or "")
                for msg in ("port is already allocated", "address already in use")
            ):
                raise
    raise RuntimeError("No available Kafka test port")


@dataclass(frozen=True)
class Topic:
    broker: Broker
    name: str
    partitions: list[TopicPartition]

    def offsets(self):
        result = self.broker.admin.list_consumer_group_offsets(
            GROUP, partitions=self.partitions
        )
        return {tp.partition: value.offset for tp, value in result.items()}

    @contextmanager
    def assigned_consumer(self):
        """Read the strict group's position without joining a rebalance."""
        self.broker.verify()
        consumer = KafkaConsumer(
            bootstrap_servers=self.broker.endpoint,
            group_id=GROUP,
            enable_auto_commit=False,
            auto_offset_reset="none",
            request_timeout_ms=15000,
            session_timeout_ms=10000,
        )
        try:
            consumer.assign(self.partitions)
            yield consumer
        finally:
            consumer.close(autocommit=False, timeout_ms=2000)

    def require_missing_offsets(self):
        # The first coordinator lookup may still be creating __consumer_offsets.
        deadline = time.monotonic() + 20
        while True:
            try:
                existing = self.offsets()
                break
            except KafkaError as exc:
                if not exc.retriable or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        if existing != {tp.partition: -1 for tp in self.partitions}:
            raise RuntimeError("Expected no existing offsets on fresh test partitions")

    def initialize(self):
        with self.assigned_consumer() as consumer:
            zero = dict.fromkeys(self.partitions, 0)
            if (
                consumer.beginning_offsets(self.partitions) != zero
                or consumer.end_offsets(self.partitions) != zero
            ):
                raise RuntimeError("Refusing to initialize a nonempty topic")
            self.require_missing_offsets()
            consumer.commit(
                offsets={tp: OffsetAndMetadata(0, "", -1) for tp in self.partitions},
                timeout_ms=10000,
            )
        assert self.offsets() == {tp.partition: 0 for tp in self.partitions}
        print(f"Verified initial group offsets for {self.name}")


@pytest.fixture
def topic(broker, request):
    count = getattr(request, "param", 1)
    topic = create_topic(broker, count)
    topic.initialize()
    return topic


def create_topic(broker, count):
    """Create an empty topic without installing group offsets."""
    name = "sentinel-test-" + uuid4().hex
    broker.verify()
    broker.admin.create_topics([NewTopic(name, count, 1)], timeout_ms=10000)
    deadline = time.monotonic() + 10
    while True:
        (info,) = broker.admin.describe_topics([name])
        leaders = {
            p["partition"]
            for p in info["partitions"]
            if not p["error_code"] and p["leader"] == 1
        }
        if not info["error_code"] and leaders == set(range(count)):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Kafka topic leaders unavailable")
        time.sleep(0.1)
    return Topic(broker, name, [TopicPartition(name, i) for i in range(count)])


@pytest.fixture
def produce(topic):
    producer = KafkaProducer(
        bootstrap_servers=topic.broker.endpoint, acks="all", max_block_ms=10000
    )

    def send(value, partition=0):
        return producer.send(
            topic.name, key=b"test", value=value, partition=partition
        ).get(timeout=10)

    try:
        yield send
    finally:
        producer.close(timeout=5)


@asynccontextmanager
async def delivery(topic, sessions, **options):
    from app.backend.services.kafka_delivery import KafkaDeliveryCoordinator

    coordinator = KafkaDeliveryCoordinator(
        sessions, bootstrap_servers=topic.broker.endpoint, topic=topic.name, **options
    )
    task = asyncio.create_task(coordinator.run())
    await asyncio.sleep(0)

    async def committed(expected):
        deadline = time.monotonic() + 20
        while True:
            if task.done():
                await task
                raise RuntimeError("Coordinator exited early")
            observed = topic.offsets()
            if observed == expected:
                return
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"Expected offsets {expected}, observed {observed}"
                )
            await asyncio.sleep(0.05)

    try:
        yield committed
    finally:
        stopped = await coordinator.stop()
        await asyncio.wait_for(task, timeout=8)
        assert stopped


@pytest.fixture
def database(server, models, request):
    db = server.new_database()
    migrated = getattr(request, "param", "fresh") == "migrated"
    if migrated:
        with server.connect(db) as conn:
            conn.execute(pg.LEGACY)
            conn.execute(pg.MIGRATION)
            conn.execute(MIGRATION_002)

    async def create():
        engine = server.engine(db)
        try:
            async with engine.begin() as conn:
                if migrated:
                    await conn.run_sync(models.Patient.__table__.create)
                else:
                    await conn.run_sync(models.Base.metadata.create_all)
                await conn.execute(
                    models.Patient.__table__.insert(),
                    {"id": "patient-a", "full_name": "patient-a"},
                )
        finally:
            await engine.dispose()

    asyncio.run(create())
    return db


@pytest.fixture
def run(server, database):
    async def execute(scenario):
        engine = server.engine(database)
        try:
            await scenario(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return lambda scenario: asyncio.run(execute(scenario))
