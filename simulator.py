"""Publish synthetic vitals to an explicit Kafka destination. See --help."""

import argparse
import json
import logging
import os
import random
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

from dotenv import load_dotenv
from kafka import KafkaProducer
from kafka.errors import KafkaError

load_dotenv()

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger("simulator")

# ---------------------------------------------------------------------------
SEND_INTERVAL: float = float(os.getenv("SEND_INTERVAL_SECONDS", "2"))
CRITICAL_CHANCE: float = float(os.getenv("CRITICAL_CHANCE", "0.10"))
WARNING_CHANCE: float = float(os.getenv("WARNING_CHANCE", "0.15"))

# Validate probability config at startup
if CRITICAL_CHANCE + WARNING_CHANCE >= 1.0:
    raise ValueError(
        f"CRITICAL_CHANCE ({CRITICAL_CHANCE}) + WARNING_CHANCE ({WARNING_CHANCE}) "
        f"must be less than 1.0"
    )

# Pre-compute NORMAL threshold once rather than every call to generate_vitals
_WARNING_THRESHOLD: float = CRITICAL_CHANCE + WARNING_CHANCE

# Status icons for terminal output
_STATUS_ICON: dict[str, str] = {"CRITICAL": "🔴", "WARNING": "🟡", "NORMAL": "🟢"}


# ---------------------------------------------------------------------------
# Vitals generation
# ---------------------------------------------------------------------------


@dataclass
class VitalsReading:
    """A single simulated vitals reading for one patient."""

    patient_id: str
    timestamp: str
    heart_rate: int
    spo2: int
    status: str
    event_id: UUID = field(default_factory=uuid4)

    def to_dict(self) -> dict:
        return {
            "patient_id": self.patient_id,
            "timestamp": self.timestamp,
            "heart_rate": self.heart_rate,
            "spo2": self.spo2,
            "status": self.status,
            "event_id": str(self.event_id),
        }


def generate_vitals(patient_id: str) -> VitalsReading:
    """
    Generate a simulated vitals reading with realistic probability distribution.

    Alert probabilities (configurable via env vars):
      - CRITICAL (~10%) : HR 121–160 BPM — tachycardia
      - WARNING  (~15%) : HR 101–120 BPM — elevated
      - NORMAL   (~75%) : HR  60– 99 BPM — healthy range
    """
    roll = random.random()

    if roll < CRITICAL_CHANCE:
        heart_rate, status = random.randint(121, 160), "CRITICAL"
    elif roll < _WARNING_THRESHOLD:
        heart_rate, status = random.randint(101, 120), "WARNING"
    else:
        heart_rate, status = random.randint(60, 99), "NORMAL"

    return VitalsReading(
        patient_id=patient_id,
        timestamp=datetime.now(timezone.utc).isoformat(),
        heart_rate=heart_rate,
        spo2=random.randint(94, 99),
        status=status,
    )


# ---------------------------------------------------------------------------
# Kafka producer
# ---------------------------------------------------------------------------


def build_producer(servers: str) -> Optional[KafkaProducer]:
    """
    Create and return a KafkaProducer, or None if the broker is unreachable.

    Producer is tuned for small, frequent messages:
      - acks="all"          → durability: leader + all in-sync replicas confirm
      - linger_ms=20        → batch messages within a 20 ms window (fewer syscalls)
      - batch_size=16_384   → 16 KB batch cap — plenty for vitals payloads
      - compression_type    → gzip reduces wire size by ~60-70% on JSON
      - retries=5           → automatic retry on transient broker errors
    """
    try:
        producer = KafkaProducer(
            bootstrap_servers=servers,
            max_block_ms=10_000,
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            key_serializer=lambda k: k.encode("utf-8") if k else None,
            acks="all",
            retries=5,
            retry_backoff_ms=500,
            linger_ms=20,
            batch_size=16_384,
            compression_type="gzip",
        )
        logger.info("Kafka producer initialized")
        return producer
    except KafkaError as exc:
        logger.error(f"❌ Could not connect to Kafka: {exc}")
        return None


def on_send_error(exc: Exception) -> None:
    """Callback invoked by the Kafka producer on a failed async send."""
    logger.error(f"❌ Kafka send error: {exc}")


def send_demo(producer: KafkaProducer, topic: str, patient_id: str) -> None:
    timestamp = datetime.now(timezone.utc).isoformat()
    normal = VitalsReading(patient_id, timestamp, 75, 98, "NORMAL").to_dict()
    abnormal = VitalsReading(patient_id, timestamp, 135, 96, "CRITICAL").to_dict()
    malformed = {"patient_id": patient_id}  # Missing required event fields
    for payload in (normal, abnormal, abnormal, malformed):
        result = producer.send(topic, key=patient_id, value=payload).get(timeout=10)
        logger.info("Confirmed partition=%s offset=%s", result.partition, result.offset)


def run_simulator(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bootstrap-servers", required=True)
    parser.add_argument("--topic", required=True)
    parser.add_argument(
        "--patient-id",
        required=True,
        action="append",
        help="Repeat for synthetic patients",
    )
    parser.add_argument(
        "--demo", action="store_true", help="Send four records and exit"
    )
    args = parser.parse_args(argv)
    patients = args.patient_id
    topic = args.topic
    for value in [*args.bootstrap_servers.split(","), topic, *patients]:
        if not value or value != value.strip():
            parser.error("Servers, topic and patient IDs must be nonblank and trimmed")
    if args.demo and len(patients) != 1:
        parser.error("--demo requires exactly one synthetic patient")

    producer = build_producer(args.bootstrap_servers)
    if producer is None:
        sys.exit(1)
    try:
        if args.demo:
            send_demo(producer, topic, patients[0])
        else:
            run_continuous(producer, topic, patients)
    finally:
        try:
            producer.flush(timeout=10)
        finally:
            producer.close(timeout=10)


def run_continuous(producer: KafkaProducer, topic: str, patients: list[str]) -> None:
    # ── Graceful shutdown via OS signals ─────────────────────────────────
    _stop = False

    def _handle_signal(sig, _frame):
        nonlocal _stop
        logger.info(
            f"\n⚠️  Signal {sig} received — finishing current cycle then stopping..."
        )
        _stop = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    # ── Startup banner ────────────────────────────────────────────────────
    logger.info(
        f"🚀 Simulator started  |  topic: {topic}  |  "
        f"patients: {len(patients)}  |  interval: {SEND_INTERVAL}s / cycle"
    )
    logger.info(f"   Pool  : {patients}")
    logger.info(
        f"   Rates : CRITICAL={CRITICAL_CHANCE:.0%}  "
        f"WARNING={WARNING_CHANCE:.0%}  "
        f"NORMAL={(1 - CRITICAL_CHANCE - WARNING_CHANCE):.0%}"
    )
    logger.info("   Ctrl+C to stop\n")

    sent = 0
    cycle = 0

    try:
        while not _stop:
            cycle += 1
            cycle_start = time.monotonic()

            # Send one reading per patient in this cycle
            for patient_id in patients:
                if _stop:
                    break

                reading = generate_vitals(patient_id)

                # Use patient_id as Kafka key → same patient always routes to
                # the same partition, preserving per-patient message ordering
                producer.send(
                    topic,
                    key=patient_id,
                    value=reading.to_dict(),
                ).add_errback(on_send_error)

                sent += 1
                icon = _STATUS_ICON.get(reading.status, "⚪")
                logger.info(
                    f"{icon} [cycle {cycle:04d} | #{sent:05d}]  "
                    f"Patient: {patient_id:<14}  |  "
                    f"HR: {reading.heart_rate:>3} BPM  |  "
                    f"SpO2: {reading.spo2}%  |  "
                    f"{reading.status}"
                )

            # Sleep for the remainder of the interval so the cycle time stays
            # constant even if sending multiple patients takes a little time
            elapsed = time.monotonic() - cycle_start
            sleep_time = max(0.0, SEND_INTERVAL - elapsed)
            if sleep_time > 0:
                time.sleep(sleep_time)

    finally:
        logger.info("Stopping after %s queued readings", sent)


if __name__ == "__main__":
    run_simulator()
