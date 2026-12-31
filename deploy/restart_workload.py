"""Bounded synthetic workload. Run via stdin in the isolated demo API only."""

import argparse
import json
import os
import signal
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
from kafka import KafkaConsumer, KafkaProducer
from kafka.admin import KafkaAdminClient

from deploy.demo import (
    BROKER,
    GROUP,
    PARTITION,
    check_assignment,
    check_cluster,
    check_target,
)

PATIENT = "PAT-DEMO0001"


def workload(run):
    """Each returned element is the exact value sent on the wire."""
    from simulator import VitalsReading

    values = []
    epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for batch in range(2):
        for i in range(40):
            offset = len(values)
            reading = VitalsReading(
                PATIENT,
                (epoch + timedelta(seconds=offset)).isoformat(),
                75 if i < 20 else 135,
                98,
                "NORMAL" if i < 20 else "CRITICAL",
                uuid5(NAMESPACE_URL, f"sentinel-demo/{run}/{offset}"),
            )
            values.append(json.dumps(reading.to_dict()).encode())
        start = 20 + 5 * batch
        values.extend(values[start : start + 5])
        for i in range(5):
            values.append(
                json.dumps({"patient_id": PATIENT, "invalid": 5 * batch + i}).encode()
            )
    return values


def reconcile(values, alerts, rejections):
    expected = set()
    invalid = set()
    for offset, raw in enumerate(values):
        row = json.loads(raw)
        if offset % 50 >= 45:
            invalid.add(
                (
                    PARTITION.topic,
                    0,
                    offset,
                    "INVALID_EVENT",
                    sha256(raw).hexdigest(),
                    None,
                )
            )
        elif 20 <= offset % 50 < 40:
            expected.add(
                (
                    UUID(row["event_id"]),
                    PATIENT,
                    row["heart_rate"],
                    row["status"],
                    datetime.fromisoformat(row["timestamp"]),
                    "PENDING",
                    0,
                    None,
                )
            )
    if len(alerts) != len(expected) or set(alerts) != expected:
        raise RuntimeError("Pending alert identity, content or multiplicity mismatch")
    if len(rejections) != len(invalid) or set(rejections) != invalid:
        raise RuntimeError("Rejection position, fingerprint or multiplicity mismatch")


def database(values):
    with psycopg.connect(
        host="demo-db",
        dbname="sentinel_demo",
        user="demo",
        password=os.environ["POSTGRES_PASSWORD"],
        connect_timeout=5,
    ) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if conn.execute("SELECT id, full_name FROM patients").fetchall() != [
            (PATIENT, "Synthetic Demo")
        ]:
            raise RuntimeError("Unexpected seed")
        alerts = conn.execute("""SELECT event_id, patient_id, heart_rate, status, event_timestamp,
                             enrichment_status, enrichment_attempts, ai_advice FROM clinical_alerts""").fetchall()
        rejected = conn.execute("""SELECT source_topic, source_partition, source_offset, error_code,
                               payload_sha256, event_id FROM ingestion_rejections""").fetchall()
        reconcile(values, alerts, rejected)
        print(
            f"Matched {len(alerts)} unique pending alerts and {len(rejected)} rejections",
            flush=True,
        )


def position(admin, observer, committed, end, active):
    if active:
        check_assignment(admin)
    else:
        (group,) = admin.describe_consumer_groups([GROUP])
        if group.state != "Empty" or group.members:
            raise RuntimeError("Expected an inactive group")
    actual = observer.committed(PARTITION, timeout_ms=5000)
    tail = observer.end_offsets([PARTITION])[PARTITION]
    if (actual, tail) != (committed, end):
        raise RuntimeError("Unexpected saved or end offset")
    print(
        f"active={active} committed={actual} end={tail} lag={tail - actual}", flush=True
    )


def publish(producer, values, base):
    if (base, len(values)) not in ((0, 50), (50, 50)):
        raise ValueError("Expected one fixed batch")
    started = time.monotonic()
    for offset, value in enumerate(values, base):
        ack = producer.send(
            PARTITION.topic, key=PATIENT.encode(), partition=0, value=value
        ).get(timeout=10)
        if (ack.topic, ack.partition, ack.offset) != (PARTITION.topic, 0, offset):
            raise RuntimeError("Unexpected acknowledgment")
    print(f"acknowledged=50 publish_s={time.monotonic() - started:.6f}", flush=True)
    return started


def drain(observer, base, started):
    previous = base
    first_progress = None
    while True:
        current = observer.committed(PARTITION, timeout_ms=5000)
        if current is None or not previous <= current <= base + 50:
            raise RuntimeError("Unexpected position during drain")
        if current > base and first_progress is None:
            first_progress = time.monotonic()
            print(
                f"first_progress={current} elapsed_s={first_progress - started:.6f}",
                flush=True,
            )
        if current == base + 50:
            print(
                f"commit_observed={current} elapsed_s={time.monotonic() - started:.6f}",
                flush=True,
            )
            return
        previous = current
        time.sleep(0.05)


def run(action, admin, observer, values):
    if action == "stopped":
        position(admin, observer, 100, 100, False)
        database(values)
        return
    if action == "recover":
        position(admin, observer, 50, 100, False)
        database(values[:50])
        print("Ready for ingestion restart", flush=True)
        drain(observer, 50, time.monotonic())
        position(admin, observer, 100, 100, True)
        database(values)
        return

    if action not in ("first", "second"):
        raise ValueError("Unknown workload stage")
    first = action == "first"
    base = 0 if first else 50
    position(admin, observer, base, base, first)
    database(values[:base])
    producer = KafkaProducer(
        bootstrap_servers=BROKER, acks="all", retries=0, max_block_ms=5000
    )
    try:
        if producer.partitions_for(PARTITION.topic) != {0}:
            raise RuntimeError("Expected a single partition")
        started = publish(producer, values[base : base + 50], base)
        if first:
            drain(observer, 0, started)
    finally:
        producer.close(timeout=5)
    position(admin, observer, 50, base + 50, first)
    database(values[:50])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("first", "second", "recover", "stopped"))
    action = parser.parse_args().action
    signal.alarm(60)
    check_target(os.environ)
    cluster = os.environ["DEMO_CLUSTER_ID"]
    with closing(
        KafkaAdminClient(bootstrap_servers=BROKER, request_timeout_ms=10000)
    ) as admin:
        check_cluster(admin, cluster)
        observer = KafkaConsumer(
            bootstrap_servers=BROKER,
            group_id=GROUP,
            enable_auto_commit=False,
            auto_offset_reset="none",
            request_timeout_ms=15000,
        )
        try:
            observer.assign([PARTITION])
            run(action, admin, observer, workload(cluster))
        finally:
            observer.close(autocommit=False, timeout_ms=2000)


if __name__ == "__main__":
    main()
