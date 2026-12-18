"""Synthetic PDFs only. No services, model clients or application settings."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.vector_db import document_preparation as prep


def pdf_bytes(*pages: str, encrypted: bool = False) -> bytes:
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        if not text:
            continue
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 10 700 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = stream
    if encrypted:
        writer.encrypt("synthetic")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.fixture
def source(tmp_path):
    return prep.PdfSource(tmp_path / "temporary.bin", "guide.pdf")


def test_deterministic_content_and_provenance(source):
    text = "a" * 1000 + "b" * 900
    data = pdf_bytes(text, "", "last")
    source.path.write_bytes(data)
    document = prep.prepare_pdf(source)
    assert isinstance(document, prep.PreparedDocument)
    assert document == prep.prepare_pdf(source)
    assert document.source_name == "guide.pdf"
    assert document.content_sha256 == sha256(data).hexdigest()
    assert document.page_count == 3
    assert document.config.version == 1
    assert document.chunks == (
        prep.PreparedChunk(0, 1, 0, 1000, text[:1000]),
        prep.PreparedChunk(1, 1, 900, 1900, text[900:]),
        prep.PreparedChunk(2, 3, 0, 4, "last"),
    )


def test_names_and_configuration_are_independent_of_digest(source):
    source.path.write_bytes(pdf_bytes("abcdefgh"))
    renamed = prep.PdfSource(source.path, "renamed.pdf")
    first, second = prep.prepare_batch([source, renamed])
    assert first.source_name != second.source_name
    assert first.content_sha256 == second.content_sha256
    assert first.chunks == second.chunks
    config = prep.PreparationConfig(chunk_size=5, chunk_overlap=2)
    changed = prep.prepare_pdf(source, config)
    assert changed.config == config != first.config
    assert changed.content_sha256 == first.content_sha256
    assert [chunk.text for chunk in changed.chunks] == ["abcde", "defgh"]


def test_snapshot_survives_path_replacement(source, monkeypatch):
    original = pdf_bytes("first")
    source.path.write_bytes(original)
    reader = prep.PdfReader

    def replace_then_parse(stream, **kwargs):
        source.path.write_bytes(pdf_bytes("second"))
        return reader(stream, **kwargs)

    monkeypatch.setattr(prep, "PdfReader", replace_then_parse)
    result = prep.prepare_pdf(source)
    assert result.content_sha256 == sha256(original).hexdigest()
    assert result.chunks[0].text == "first"
    assert prep.prepare_pdf(source).content_sha256 != result.content_sha256


@pytest.mark.parametrize("size, overlap", [(0, 0), (5, -1), (5, 5), (4, 5)])
def test_invalid_config(size, overlap):
    with pytest.raises(ValueError):
        prep.PreparationConfig(size, overlap)


@pytest.mark.parametrize(
    "data, error",
    [
        (b"", prep.PreparationError.INVALID_PDF),
        (b"%PDF-1.7\nbroken", prep.PreparationError.INVALID_PDF),
        (pdf_bytes("", "   "), prep.PreparationError.EMPTY_TEXT),
        (pdf_bytes("locked", encrypted=True), prep.PreparationError.ENCRYPTED),
    ],
)
def test_explicit_failures(source, data, error):
    source.path.write_bytes(data)
    assert prep.prepare_pdf(source) == prep.PreparationFailure("guide.pdf", error)


def test_batch_isolates_failures_in_order(source):
    source.path.write_bytes(pdf_bytes("ok"))
    missing = prep.PdfSource(source.path.with_name("missing"), "missing.pdf")
    broken = prep.PdfSource(source.path.with_name("bad"), "bad.pdf")
    broken.path.write_bytes(b"broken")
    good = prep.prepare_pdf(source)
    assert isinstance(good, prep.PreparedDocument)
    assert prep.prepare_batch([source, missing, broken, source]) == [
        good,
        prep.PreparationFailure("missing.pdf", prep.PreparationError.READ_FAILED),
        prep.PreparationFailure("bad.pdf", prep.PreparationError.INVALID_PDF),
        good,
    ]


def test_batch_limits_before_reading(source, monkeypatch):
    assert prep.prepare_batch([]) == []
    assert (
        len(prep.prepare_batch([source] * prep.MAX_BATCH_FILES)) == prep.MAX_BATCH_FILES
    )
    monkeypatch.setattr(Path, "open", lambda *_: pytest.fail("unexpected file read"))
    with pytest.raises(ValueError, match="At most"):
        prep.prepare_batch(source for _ in range(prep.MAX_BATCH_FILES + 1))


def test_file_limit_and_source_name(source, monkeypatch):
    data = pdf_bytes("ok")
    source.path.write_bytes(data)
    monkeypatch.setattr(prep, "MAX_FILE_BYTES", len(data))
    assert isinstance(prep.prepare_pdf(source), prep.PreparedDocument)
    monkeypatch.setattr(prep, "MAX_FILE_BYTES", len(data) - 1)
    assert prep.prepare_pdf(source).error == prep.PreparationError.TOO_LARGE
    invalid = prep.PdfSource(source.path, "folder/name.pdf")
    assert prep.prepare_pdf(invalid).error == prep.PreparationError.INVALID_NAME


@pytest.mark.parametrize("limit, value", [("MAX_WINDOWS", 1), ("MAX_WINDOW_CHARS", 9)])
def test_window_budget_counts_overlap_and_discards_partial_result(
    source, monkeypatch, limit, value
):
    source.path.write_bytes(pdf_bytes("abcdefgh"))
    monkeypatch.setattr(prep, limit, value)
    result = prep.prepare_pdf(source, prep.PreparationConfig(5, 2))
    assert result == prep.PreparationFailure(
        "guide.pdf", prep.PreparationError.WINDOW_LIMIT
    )
