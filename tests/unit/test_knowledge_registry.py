"""Offline registry checks. Compile PostgreSQL DDL without a driver or connection."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import CheckConstraint, create_mock_engine

from app.vector_db.document_preparation import PreparationConfig
from app.vector_db.registry_contracts import (
    IndexConfiguration,
    IndexStatus,
    RevisionIdentity,
)
from app.vector_db.registry_models import KnowledgeDocument, RegistryBase


@pytest.fixture
def config():
    return IndexConfiguration(
        preparation=PreparationConfig(),
        parser_name="synthetic",
        parser_version="1.0",
        embedding_provider="fake",
        model_name="test-α",
        model_sha256="a" * 64,
    )


def test_canonical_utf8_and_preparation_version(config):
    expected = (
        '{"dimension":768,"embedding_provider":"fake","model_name":"test-α",'
        '"model_sha256":"' + "a" * 64 + '","parser_name":"synthetic",'
        '"parser_version":"1.0","preparation":{"chunk_overlap":100,'
        '"chunk_size":1000,"version":1}}'
    )
    assert config.canonical_json() == expected
    assert config.fingerprint == sha256(expected.encode("utf-8")).hexdigest()
    assert replace(config).fingerprint == config.fingerprint


@pytest.mark.parametrize(
    "changes",
    [
        {"preparation": PreparationConfig(chunk_size=900)},
        {"preparation": PreparationConfig(chunk_overlap=90)},
        {"parser_name": "another"},
        {"parser_version": "2.0"},
        {"embedding_provider": "another"},
        {"model_name": "test-β"},
        {"model_sha256": "b" * 64},
    ],
)
def test_same_dimension_does_not_establish_compatibility(config, changes):
    other = replace(config, **changes)
    assert other.dimension == config.dimension == 768
    assert other.fingerprint != config.fingerprint


@pytest.mark.parametrize(
    "changes",
    [
        {"dimension": 384},
        {"dimension": 768.0},
        {"model_name": " "},
        {"model_sha256": "x" * 64},
        {"model_sha256": "a" * 63},
        {"parser_version": ""},
        {"parser_name": "parser\x00"},
        {"embedding_provider": None},
        {"preparation": {}},
    ],
)
def test_invalid_configuration(config, changes):
    with pytest.raises((TypeError, ValueError)):
        replace(config, **changes)


def test_revision_identity_is_document_scoped():
    original = RevisionIdentity(UUID(int=1), "a" * 64)
    assert replace(original) == original
    assert replace(original, document_id=UUID(int=2)) != original
    assert replace(original, content_sha256="b" * 64) != original
    with pytest.raises(TypeError):
        RevisionIdentity("name.pdf", original.content_sha256)
    with pytest.raises(ValueError):
        replace(original, content_sha256="bad")
    assert KnowledgeDocument.id.default is None
    assert KnowledgeDocument.id.server_default is None


def test_revision_provenance_is_required_but_not_part_of_identity():
    revisions = RegistryBase.metadata.tables["public.knowledge_revisions"]
    assert not revisions.c.source_name.nullable
    assert not revisions.c.created_at.nullable
    assert revisions.c.created_at.type.timezone
    assert revisions.c.created_at.server_default is not None
    identity = next(
        c for c in revisions.constraints if c.name == "uq_revisions_content"
    )
    assert identity.columns.keys() == ["document_id", "content_sha256"]


def test_registry_ddl_is_isolated_and_named():
    migration = (
        Path(__file__).resolve().parents[2] / "migrations/003_knowledge_registry.sql"
    ).read_text()
    statements = []

    def capture(statement, *args, **kwargs):
        statements.append(str(statement.compile(dialect=engine.dialect)))

    engine = create_mock_engine("postgresql://", capture)
    RegistryBase.metadata.create_all(engine, checkfirst=False)
    ddl = " ".join(" ".join(statements).split())
    migration = " ".join(migration.split())
    assert set(RegistryBase.metadata.tables) == {
        "public.knowledge_documents",
        "public.knowledge_revisions",
        "public.knowledge_indexes",
        "public.knowledge_chunks",
    }
    for table in RegistryBase.metadata.tables.values():
        for constraint in table.constraints:
            if constraint.name:
                assert f"CONSTRAINT {constraint.name} " in migration
                assert f"CONSTRAINT {constraint.name} " in ddl
            if (
                isinstance(constraint, CheckConstraint)
                and constraint.name != "ck_indexes_status"
            ):
                # Compare the literal check expressions independently of SQL layout.
                expression = "".join(str(constraint.sqltext).split())
                assert expression in "".join(migration.split())
                assert expression in "".join(ddl.split())
    for source in (ddl, migration):
        assert "vector(768)" in source.lower()
        assert "CREATE TRIGGER guard_documents" in source
        assert "CREATE TRIGGER guard_revisions" in source
        assert "CREATE TRIGGER guard_indexes" in source
        for key in (
            "id",
            "document_id",
            "revision_id",
            "configuration",
            "config_sha256",
            "expected_chunks",
            "expected_pages",
        ):
            assert f"NEW.{key}" in source and f"OLD.{key}" in source
        assert "FOREIGN KEY (id, active_index_id)" in source.replace("KEY(", "KEY (")
        assert "FOREIGN KEY (document_id, revision_id)" in source.replace(
            "KEY(", "KEY ("
        )
        for status in IndexStatus:
            assert f"'{status.value}'" in source
    assert migration.rstrip().endswith("COMMIT;")
