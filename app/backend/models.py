"""
SQLAlchemy ORM models for Sentinel Health Agent.

Tables:
  - patients            → Patient demographics (PII-sensitive)
  - medical_history     → Medical history, one-to-one with patients
  - clinical_alerts     → Real-time alerts triggered by abnormal vitals
  - ingestion_rejections → Kafka rejection metadata without record bodies
"""

from datetime import datetime, timezone

from sqlalchemy import (
    UUID,
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, relationship

from app.utils.config import (
    POSTGRES_CLINICAL_ALERTS_TABLE,
    POSTGRES_MEDICAL_HISTORY_TABLE,
    POSTGRES_PATIENTS_TABLE,
)


def _utcnow() -> datetime:
    """Return a timezone-aware UTC datetime — used as SQLAlchemy column defaults."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Base class for all ORM models (SQLAlchemy 2.x style)."""

    pass


class Patient(Base):
    """Core patient demographics — PII-sensitive table."""

    __tablename__ = POSTGRES_PATIENTS_TABLE

    id = Column(String, primary_key=True, index=True)  # e.g. "PAT-3F2A1B4C"
    full_name = Column(String(200), nullable=False)
    date_of_birth = Column(Date, nullable=True)
    gender = Column(String(20), nullable=True)
    contact_phone = Column(String(30), nullable=True)
    contact_email = Column(String(200), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    # One-to-one with MedicalHistory; one-to-many with ClinicalAlert
    medical_history = relationship(
        "MedicalHistory", back_populates="patient", uselist=False
    )
    alerts = relationship("ClinicalAlert", back_populates="patient")


class MedicalHistory(Base):
    """Separate table for sensitive medical history — isolated for data safety."""

    __tablename__ = POSTGRES_MEDICAL_HISTORY_TABLE

    id = Column(Integer, primary_key=True, index=True)
    patient_id = Column(
        String, ForeignKey(f"{POSTGRES_PATIENTS_TABLE}.id"), nullable=False, unique=True
    )
    allergies = Column(Text, nullable=True)
    current_medications = Column(Text, nullable=True)
    chronic_conditions = Column(Text, nullable=True)
    past_surgeries = Column(Text, nullable=True)
    family_history = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    patient = relationship("Patient", back_populates="medical_history")


class ClinicalAlert(Base):
    """Real-time clinical alerts triggered by abnormal vital signs."""

    __tablename__ = POSTGRES_CLINICAL_ALERTS_TABLE
    __table_args__ = (
        CheckConstraint("status IN ('NORMAL', 'WARNING', 'CRITICAL')"),
        UniqueConstraint("event_id", name="uq_clinical_alerts_event_id"),
        CheckConstraint(
            "enrichment_status IN ('LEGACY', 'PENDING', 'PROCESSING', "
            "'RETRY_PENDING', 'COMPLETED', 'FAILED')",
            name="ck_clinical_alerts_enrichment_status",
        ),
        CheckConstraint(
            "enrichment_status = 'LEGACY' OR (event_id IS NOT NULL AND event_timestamp IS NOT NULL)",
            name="ck_clinical_alerts_event_identity",
        ),
        CheckConstraint(
            "enrichment_attempts >= 0", name="ck_clinical_alerts_enrichment_attempts"
        ),
        CheckConstraint(
            "(enrichment_status = 'PROCESSING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (enrichment_status <> 'PROCESSING' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_clinical_alerts_lease",
        ),
        CheckConstraint(
            "(enrichment_status = 'RETRY_PENDING') = (next_retry_at IS NOT NULL)",
            name="ck_clinical_alerts_retry_schedule",
        ),
        CheckConstraint(
            "enrichment_status <> 'COMPLETED' "
            "OR (ai_advice IS NOT NULL AND ai_advice ~ '[^[:space:]]' AND enriched_at IS NOT NULL)",
            name="ck_clinical_alerts_completed",
        ),
        Index(
            "ix_clinical_alerts_pending",
            "id",
            postgresql_where=text("enrichment_status = 'PENDING'"),
        ),
        Index(
            "ix_clinical_alerts_retry_due",
            "next_retry_at",
            "id",
            postgresql_where=text("enrichment_status = 'RETRY_PENDING'"),
        ),
        Index(
            "ix_clinical_alerts_expired_lease",
            "lease_expires_at",
            "id",
            postgresql_where=text("enrichment_status = 'PROCESSING'"),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    patient_id = Column(
        String, ForeignKey(f"{POSTGRES_PATIENTS_TABLE}.id"), nullable=True
    )
    heart_rate = Column(Integer)
    status = Column(String)
    ai_advice = Column(Text)
    timestamp = Column(DateTime(timezone=True), default=_utcnow)

    event_id = Column(UUID(as_uuid=True), nullable=True)
    event_timestamp = Column(DateTime(timezone=True), nullable=True)
    # Old writers omit workflow fields. Only explicit workflow states enter the queue.
    enrichment_status = Column(String(20), nullable=False, server_default="LEGACY")
    enrichment_attempts = Column(Integer, nullable=False, server_default=text("0"))
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    lease_token = Column(UUID(as_uuid=True), nullable=True)
    last_error_code = Column(String(64), nullable=True)
    enriched_at = Column(DateTime(timezone=True), nullable=True)

    patient = relationship("Patient", back_populates="alerts")


class IngestionRejection(Base):
    """One immutable rejection per Kafka source position."""

    __tablename__ = "ingestion_rejections"
    __table_args__ = (
        UniqueConstraint(
            "source_topic",
            "source_partition",
            "source_offset",
            name="uq_ingestion_rejections_source",
        ),
        CheckConstraint(
            "source_topic ~ '^[A-Za-z0-9._-]+$' AND source_topic NOT IN ('.', '..')",
            name="ck_ingestion_rejections_topic",
        ),
        CheckConstraint(
            "source_partition >= 0", name="ck_ingestion_rejections_partition"
        ),
        CheckConstraint("source_offset >= 0", name="ck_ingestion_rejections_offset"),
        CheckConstraint(
            "error_code IN ('MALFORMED_JSON', 'INVALID_ENCODING', 'INVALID_EVENT', "
            "'UNKNOWN_PATIENT', 'EVENT_ID_CONFLICT')",
            name="ck_ingestion_rejections_code",
        ),
        CheckConstraint(
            "payload_sha256 ~ '^[0-9a-f]{64}$'", name="ck_ingestion_rejections_sha256"
        ),
    )

    id = Column(BigInteger, primary_key=True)
    source_topic = Column(String(249), nullable=False)
    source_partition = Column(Integer, nullable=False)
    source_offset = Column(BigInteger, nullable=False)
    event_id = Column(UUID(as_uuid=True), nullable=True)
    error_code = Column(String(32), nullable=False)
    payload_sha256 = Column(String(64), nullable=False)
    rejected_at = Column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
