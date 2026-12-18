"""Offline PDF preparation. Source names and digests are provenance, not IDs."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from io import BytesIO
from itertools import islice
from pathlib import Path

from pypdf import PdfReader

MAX_BATCH_FILES = 16
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_WINDOWS = 4096
MAX_WINDOW_CHARS = 4_000_000


@dataclass(frozen=True, slots=True)
class PreparationConfig:
    chunk_size: int = 1000
    chunk_overlap: int = 100
    version: int = field(default=1, init=False)

    def __post_init__(self) -> None:
        if type(self.chunk_size) is not int or type(self.chunk_overlap) is not int:
            raise TypeError("Chunk size and overlap must be integers")
        if not 0 <= self.chunk_overlap < self.chunk_size:
            raise ValueError("Require 0 <= chunk_overlap < chunk_size")


@dataclass(frozen=True, slots=True)
class PdfSource:
    path: Path
    source_name: str


@dataclass(frozen=True, slots=True)
class PreparedChunk:
    ordinal: int
    page_number: int
    start: int
    end: int
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PreparedDocument:
    source_name: str
    content_sha256: str
    config: PreparationConfig
    page_count: int
    chunks: tuple[PreparedChunk, ...]


class PreparationError(StrEnum):
    INVALID_NAME = "invalid_name"
    READ_FAILED = "read_failed"
    TOO_LARGE = "too_large"
    WINDOW_LIMIT = "window_limit"
    INVALID_PDF = "invalid_pdf"
    ENCRYPTED = "encrypted"
    EMPTY_TEXT = "empty_text"


@dataclass(frozen=True, slots=True)
class PreparationFailure:
    source_name: str
    error: PreparationError


PreparationOutcome = PreparedDocument | PreparationFailure


def prepare_pdf(
    source: PdfSource, config: PreparationConfig = PreparationConfig()
) -> PreparationOutcome:
    """Parse exactly the bytes fingerprinted, without reopening the input path."""
    name = source.source_name
    if not name.strip() or any(char in name for char in ("/", "\\", "\x00")):
        return PreparationFailure(name, PreparationError.INVALID_NAME)
    try:
        with source.path.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
    except (OSError, ValueError):
        return PreparationFailure(name, PreparationError.READ_FAILED)
    if len(data) > MAX_FILE_BYTES:
        return PreparationFailure(name, PreparationError.TOO_LARGE)

    digest = sha256(data).hexdigest()
    chunks: list[PreparedChunk] = []
    remaining = MAX_WINDOW_CHARS
    windows = 0
    step = config.chunk_size - config.chunk_overlap
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted:
            return PreparationFailure(name, PreparationError.ENCRYPTED)
        page_count = len(reader.pages)
    except Exception:
        # Malformed PDFs can also trigger built-in exceptions inside pypdf.
        return PreparationFailure(name, PreparationError.INVALID_PDF)

    for index in range(page_count):
        try:
            text = reader.pages[index].extract_text()
        except Exception:
            return PreparationFailure(name, PreparationError.INVALID_PDF)
        # Fixed windows keep offsets exact even for repeated or whitespace-rich text.
        for start in range(0, len(text), step):
            end = min(start + config.chunk_size, len(text))
            remaining -= end - start
            windows += 1
            if remaining < 0 or windows > MAX_WINDOWS:
                return PreparationFailure(name, PreparationError.WINDOW_LIMIT)
            window = text[start:end]
            if window.strip():
                chunks.append(PreparedChunk(len(chunks), index + 1, start, end, window))
            if end == len(text):
                break

    if not chunks:
        return PreparationFailure(name, PreparationError.EMPTY_TEXT)
    return PreparedDocument(name, digest, config, page_count, tuple(chunks))


def prepare_batch(
    sources: Iterable[PdfSource], config: PreparationConfig = PreparationConfig()
) -> list[PreparationOutcome]:
    """Reject oversize batches before opening files. Preserve input order."""
    batch = list(islice(sources, MAX_BATCH_FILES + 1))
    if len(batch) > MAX_BATCH_FILES:
        raise ValueError(f"At most {MAX_BATCH_FILES} files per batch")
    return [prepare_pdf(source, config) for source in batch]
