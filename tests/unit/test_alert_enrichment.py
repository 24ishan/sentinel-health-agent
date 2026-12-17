"""Offline PostgreSQL metadata and DDL checks. No SQL is executed."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint, insert
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

ROOT = Path(__file__).resolve().parents[2]
PG = postgresql.dialect()


@pytest.fixture(scope="module")
def alert():
    # Isolate model imports from dotenv and the application's service configuration.
    tables = SimpleNamespace(
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        POSTGRES_PATIENTS_TABLE="patients",
        POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
    )
    with (
        patch("dotenv.load_dotenv"),
        patch.dict(sys.modules, {"app.utils.config": tables}),
    ):
        from app.backend.models import ClinicalAlert

        yield ClinicalAlert


def test_workflow_columns(alert):
    columns = alert.__table__.c
    types = {
        "event_id": "UUID",
        "event_timestamp": "TIMESTAMP WITH TIME ZONE",
        "enrichment_status": "VARCHAR(20)",
        "enrichment_attempts": "INTEGER",
        "next_retry_at": "TIMESTAMP WITH TIME ZONE",
        "lease_expires_at": "TIMESTAMP WITH TIME ZONE",
        "lease_token": "UUID",
        "last_error_code": "VARCHAR(64)",
        "enriched_at": "TIMESTAMP WITH TIME ZONE",
    }
    defaults = {"enrichment_status": "LEGACY", "enrichment_attempts": "0"}
    for name, expected in types.items():
        column = columns[name]
        assert column.type.compile(dialect=PG) == expected
        assert column.nullable == (name not in defaults)
        assert column.default is None
        if name in defaults:
            assert str(column.server_default.arg) == defaults[name]
        else:
            assert column.server_default is None
    assert columns.event_id.type.python_type is UUID
    assert columns.lease_token.type.python_type is UUID


def test_existing_alert_mapping(alert):
    table = alert.__table__
    assert table.primary_key.columns.keys() == ["id"]
    assert table.c.id.index
    assert table.c.patient_id.nullable
    assert {fk.target_fullname for fk in table.c.patient_id.foreign_keys} == {
        "patients.id"
    }
    assert alert.patient.property.back_populates == "alerts"
    assert table.c.heart_rate.type.python_type is int
    assert table.c.status.type.python_type is str
    assert (
        table.c.ai_advice.nullable
        and table.c.ai_advice.type.compile(dialect=PG) == "TEXT"
    )
    assert table.c.timestamp.type.timezone and table.c.timestamp.default.is_callable
    assert any(
        isinstance(c, CheckConstraint)
        and str(c.sqltext) == "status IN ('NORMAL', 'WARNING', 'CRITICAL')"
        for c in table.constraints
    )


def test_transitional_writer_omits_workflow_fields(alert):
    values = dict(
        patient_id="synthetic", heart_rate=130, status="CRITICAL", ai_advice="test"
    )
    row = alert(**values)
    assert all(getattr(row, name) == value for name, value in values.items())
    # Server defaults only take effect on insert, not during object construction.
    assert row.event_id is None and row.enrichment_status is None
    statement = insert(alert.__table__).values(**values).compile(dialect=PG)
    assert set(statement.params) == set(values) | {"timestamp"}


def test_named_workflow_constraints(alert):
    table = alert.__table__
    unique = [c for c in table.constraints if isinstance(c, UniqueConstraint)]
    assert [(c.name, c.columns.keys()) for c in unique] == [
        ("uq_clinical_alerts_event_id", ["event_id"])
    ]
    assert not any("event_id" in index.columns for index in table.indexes)
    checks = {
        c.name for c in table.constraints if isinstance(c, CheckConstraint) and c.name
    }
    assert checks == {
        "ck_clinical_alerts_enrichment_status",
        "ck_clinical_alerts_event_identity",
        "ck_clinical_alerts_enrichment_attempts",
        "ck_clinical_alerts_lease",
        "ck_clinical_alerts_retry_schedule",
        "ck_clinical_alerts_completed",
    }


@pytest.mark.parametrize(
    ("suffix", "keys", "state"),
    [
        ("pending", ["id"], "PENDING"),
        ("retry_due", ["next_retry_at", "id"], "RETRY_PENDING"),
        ("expired_lease", ["lease_expires_at", "id"], "PROCESSING"),
    ],
)
def test_partial_index(alert, suffix, keys, state):
    name = f"ix_clinical_alerts_{suffix}"
    index = next(i for i in alert.__table__.indexes if i.name == name)
    assert index.columns.keys() == keys
    assert str(CreateIndex(index).compile(dialect=PG)) == (
        f"CREATE INDEX {name} ON clinical_alerts ({', '.join(keys)}) "
        f"WHERE enrichment_status = '{state}'"
    )


def test_fresh_postgresql_ddl(alert):
    ddl = str(CreateTable(alert.__table__).compile(dialect=PG))
    assert "enrichment_status VARCHAR(20) DEFAULT 'LEGACY' NOT NULL" in ddl
    assert "enrichment_attempts INTEGER DEFAULT 0 NOT NULL" in ddl
    assert "ai_advice IS NOT NULL AND ai_advice ~ '[^[:space:]]'" in ddl
    assert "FOREIGN KEY(patient_id) REFERENCES patients (id)" in ddl
    assert "timestamp TIMESTAMP WITH TIME ZONE" in ddl


def test_migration_matches_workflow_constraints_and_indexes(alert):
    # Compare text only. PostgreSQL enforcement belongs to the integration suite.
    sql = (ROOT / "migrations/001_clinical_alert_enrichment.sql").read_text()
    sql = " ".join(sql.split()).replace("CHECK ( ", "CHECK (").replace(" )", ")")
    table = alert.__table__
    for constraint in table.constraints:
        if constraint.name:
            assert f"ADD CONSTRAINT {constraint.name} " in sql
            if isinstance(constraint, CheckConstraint):
                assert (
                    f"ADD CONSTRAINT {constraint.name} CHECK ({constraint.sqltext})"
                    in sql
                )
    for index in table.indexes:
        if index.dialect_options["postgresql"]["where"] is not None:
            ddl = str(CreateIndex(index).compile(dialect=PG))
            assert (
                ddl.replace("ON clinical_alerts ", "ON public.clinical_alerts ") in sql
            )
