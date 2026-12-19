"""Offline checks for explicit activation inputs and retained chunk structure."""

import asyncio
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.vector_db.registry_publication import (
    RegistryPublication,
    _structurally_complete,
)


@pytest.mark.parametrize("expected", [None, True, -1, 2**63, 1.0, "1"])
def test_generation_required_before_opening_session(expected):
    sessions = Mock()
    with pytest.raises(ValueError):
        asyncio.run(RegistryPublication(sessions).activate(uuid4(), uuid4(), expected))
    sessions.begin.assert_not_called()


@pytest.mark.parametrize("doc,index", [("name.pdf", uuid4()), (uuid4(), None)])
def test_explicit_identifiers(doc, index):
    sessions = Mock()
    with pytest.raises(TypeError):
        asyncio.run(RegistryPublication(sessions).activate(doc, index, 0))
    sessions.begin.assert_not_called()


FIRST = (0, 1, 0, 2, "αβ", True)
SECOND = (1, 3, 5, 9, "text", True)


def test_complete_structure_allows_blank_pages_and_unicode():
    assert _structurally_complete([FIRST, SECOND], 2, 4)


@pytest.mark.parametrize(
    "row",
    [
        (0, 3, 5, 9, "text", True),
        (2, 3, 5, 9, "text", True),
        (1, 0, 5, 9, "text", True),
        (1, 5, 5, 9, "text", True),
        (1, 3, -1, 3, "text", True),
        (1, 3, 5, 8, "text", True),
        (1, 3, 5, 9, "    ", True),
        (1, 3, 5, 9, "text", False),
    ],
)
def test_invalid_structure(row):
    assert not _structurally_complete([FIRST, row], 2, 4)


@pytest.mark.parametrize("rows,count", [([], 0), ([FIRST], 2), ([FIRST, SECOND], 1)])
def test_inexact_counts(rows, count):
    assert not _structurally_complete(rows, count, 4)
