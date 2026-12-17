"""Offline producer contract tests. No simulator loop or Kafka connection."""

import json
import os
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest


MEASUREMENTS = {
    "patient_id": "synthetic-1",
    "timestamp": "2026-01-01T12:00:00+00:00",
    "heart_rate": 110,
    "spo2": 97,
    "status": "WARNING",
}


@pytest.fixture(scope="module")
def simulator():
    with (
        patch.dict(
            os.environ, {"KAFKA_BOOTSTRAP_SERVERS": "offline.invalid:9092"}, clear=True
        ),
        patch("dotenv.load_dotenv"),
        patch("logging.basicConfig"),
    ):
        import simulator

    return simulator


def test_original_positional_constructor_assigns_uuid4(simulator):
    reading = simulator.VitalsReading(
        "synthetic-1", "2026-01-01T12:00:00+00:00", 110, 97, "WARNING"
    )
    assert isinstance(reading.event_id, UUID)
    assert reading.event_id.version == 4


def test_identical_measurements_are_independent_events(simulator):
    first = simulator.VitalsReading(**MEASUREMENTS)
    second = simulator.VitalsReading(**MEASUREMENTS)
    assert first.event_id != second.event_id


def test_repeated_serialization_preserves_identity_and_measurements(simulator):
    reading = simulator.VitalsReading(**MEASUREMENTS)
    expected = {**MEASUREMENTS, "event_id": str(reading.event_id)}
    assert reading.to_dict() == expected
    assert reading.to_dict() == expected


def test_explicit_identity_is_preserved_in_canonical_form(simulator):
    supplied = UUID("ABCDEFAB12344ABC8ABC0123456789AB")
    reading = simulator.VitalsReading(**MEASUREMENTS, event_id=supplied)
    assert reading.event_id == supplied
    assert reading.to_dict()["event_id"] == "abcdefab-1234-4abc-8abc-0123456789ab"


def test_generated_readings_have_distinct_uuid4_ids(simulator):
    first = simulator.generate_vitals("synthetic-1")
    second = simulator.generate_vitals("synthetic-1")
    assert first.event_id.version == second.event_id.version == 4
    assert first.event_id != second.event_id


def test_producer_serializers_preserve_identity_on_resend(simulator):
    with patch.object(simulator, "KafkaProducer") as producer:
        simulator.build_producer()
    config = producer.call_args.kwargs
    event = uuid4()
    reading = simulator.VitalsReading(**MEASUREMENTS, event_id=event)
    assert config["key_serializer"](reading.patient_id) == b"synthetic-1"
    for _ in range(3):
        payload = config["value_serializer"](reading.to_dict())
        assert json.loads(payload.decode("utf-8")) == {
            **MEASUREMENTS,
            "event_id": str(event),
        }
