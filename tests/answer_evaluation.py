"""Frozen generation-only evidence benchmark, independent of retrieval ranking."""

import json
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from uuid import UUID

import httpx

from app.vector_db.ollama_evidence_generator import DIGEST, chat_parameters
from app.vector_db.registry_answer import (
    Abstention,
    EvidenceValidationError,
    RegistryAnswer,
    _INSTRUCTIONS,
    _object,
    _payload,
)
from app.vector_db.registry_retrieval import RetrievedChunk
from tests import retrieval_evaluation as ev


def _chunk(n, label, text):
    return RetrievedChunk(
        cosine_distance=0.0,
        document_id=UUID(int=n),
        display_name=label,
        publication_generation=1,
        revision_id=UUID(int=100 + n),
        content_sha256=sha256(text.encode()).hexdigest(),
        source_name=f"{label}.txt",
        index_id=UUID(int=200 + n),
        config_sha256=sha256(b"fixed-synthetic-context-v1").hexdigest(),
        ordinal=0,
        page_number=1,
        start_offset=0,
        end_offset=len(text),
        content=text,
    )


SOURCES = {
    f"E{i}": _chunk(i, label, text) for i, (label, text) in enumerate(ev.DOCUMENTS, 1)
}

# Each required phrase must occur inside one verified quote from its source.
BADGES = ("E1", "reception desk")
CARDS = ("E2", "security office")
DOCK = ("E3", "Bay 4 of the equipment room")
BINDER = ("E5", "green maintenance binder")
BATTERIES = ("E6", "Drawer 7 of the equipment cabinet")
REQUIRED = {
    "Q1": (BADGES,),
    "Q2": (CARDS,),
    "Q3": (DOCK,),
    "Q4": (("E4", "CSV"), ("E4", "blue maintenance workstation")),
    "Q5": (BINDER,),
    "Q6": (BATTERIES,),
    "Q7": (("E4", "CSV"), ("E4", "blue maintenance workstation")),
    "Q8": (("E5", "calibration certificate"), BINDER),
    "Q9": (("E3", "Bay 4"), ("E3", "docking cradle")),
    "Q10": (BADGES,),
    "Q11": (CARDS,),
    "Q12": (BATTERIES,),
    "Q13": (DOCK,),
    "Q14": (BINDER, BATTERIES),
    "Q15": (BADGES, CARDS),
    "Q16": (),
    "Q17": (),
    "Q18": (),
}
RULES = (
    "v1 fixed E1..E6 = D1..D6, one question per chat, no history",
    "verify every citation and page span against the fixed chunk",
    "source correct iff its ID occurs in the required set",
    "each required phrase covered once if contained in a single quote on its source",
    "complete iff all phrases covered and no extra sources, else incomplete",
    "micro coverage over all required phrases, invalid and false abstain score zero",
    "Q16..18: explicit abstain correct, any valid answer unsupported",
    "invalid output separate, operational errors abort without a score",
)


def payloads():
    return tuple(
        chat_parameters(_INSTRUCTIONS, _payload(q.text, SOURCES)) | {"tools": []}
        for q in ev.QUESTIONS
    )


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint():
    ev.validate_manifest()
    manifest = (ev.MANIFEST_SHA256, DIGEST, payloads(), REQUIRED, RULES)
    return sha256(canonical(manifest).encode()).hexdigest()


FINGERPRINT = "12d1248bd6ec0ef9df02c9fab7dfae5ddc65dee5d742ca14aee3a3b0c940c7b2"


def validate():
    if fingerprint() != FINGERPRINT:
        raise ValueError("Frozen answer benchmark changed")
    for q in ev.QUESTIONS:
        required = REQUIRED[q.id]
        if {SOURCES[k].display_name for k, _ in required} != {d for d, _ in q.relevant}:
            raise ValueError("Source labels disagree")
        for key, phrase in required:
            if SOURCES[key].content.count(phrase) != 1:
                raise ValueError("Invalid reference span")


class FixedSearch:
    async def search_text(self, query, limit=6):
        if limit != 6:
            raise ValueError("Expected complete fixed context")
        return tuple(SOURCES.values())


def score(qid, result):
    required = REQUIRED[qid]
    if isinstance(result, Abstention):
        if result.reason != "model_abstention":
            raise RuntimeError("Missing fixed context")
        return {"status": "false_abstention" if required else "correct_abstention"}

    citations = []
    covered = set()
    for c in result.evidence:
        chunk = SOURCES[c.source_id]
        metadata = asdict(chunk)
        for field in ("content", "cosine_distance", "start_offset", "end_offset"):
            del metadata[field]
        if (
            any(getattr(c, k) != v for k, v in metadata.items())
            or not 0 <= c.start_offset < c.end_offset <= len(chunk.content)
            or chunk.content[c.start_offset : c.end_offset] != c.quote
        ):
            raise RuntimeError("Citation provenance mismatch")
        correct = any(key == c.source_id for key, _ in required)
        citations.append(
            {
                "source_id": c.source_id,
                "source_correct": correct,
                "start": c.start_offset,
                "end": c.end_offset,
                "quote": c.quote,
            }
        )
        for key, phrase in required:
            if key == c.source_id and phrase in c.quote:
                covered.add((key, phrase))
    missing = [span for span in required if span not in covered]
    if not required:
        status = "unsupported_answer"
    elif missing or not all(c["source_correct"] for c in citations):
        status = "incomplete"
    else:
        status = "complete"
    return {
        "status": status,
        "citations": citations,
        "covered": len(covered),
        "missing": missing,
    }


async def evaluate(generator):
    validate()
    service = RegistryAnswer(FixedSearch(), generator)
    rows = {}
    for q in ev.QUESTIONS:
        try:
            result = await service.answer(q.text)
        except EvidenceValidationError as exc:
            rows[q.id] = {"status": "invalid", "error": str(exc)}
        else:
            rows[q.id] = score(q.id, result)
    citations = [c for row in rows.values() for c in row.get("citations", [])]
    total = sum(map(len, REQUIRED.values()))
    covered = sum(row.get("covered", 0) for row in rows.values())
    return {
        "fingerprint": FINGERPRINT,
        "questions": rows,
        "answerable": Counter(rows[k]["status"] for k in REQUIRED if REQUIRED[k]),
        "unsupported": Counter(rows[k]["status"] for k in REQUIRED if not REQUIRED[k]),
        "verified_citations": len(citations),
        "correct_source_citations": sum(c["source_correct"] for c in citations),
        "required": total,
        "covered": covered,
        "coverage": covered / total,
    }


class RequestGuard:
    """Pin the explicitly supplied base URL and the entire ordered wire schedule."""

    def __init__(self, endpoint):
        validate()
        url = httpx.URL(endpoint)
        if (
            url.scheme != "http"
            or not url.host
            or url.port != 11434
            or url.userinfo
            or url.raw_path != b"/"
            or url.fragment
        ):
            raise ValueError("Expected an explicit authorized HTTP base URL")
        self.tags = url.copy_with(path="/api/tags")
        self.chat = url.copy_with(path="/api/chat")
        self.expected = tuple(map(canonical, payloads()))
        self.gets = self.posts = 0

    async def __call__(self, request):
        if request.headers.get("host") != self.tags.netloc.decode("ascii") or any(
            k in request.headers
            for k in ("authorization", "proxy-authorization", "cookie")
        ):
            raise RuntimeError("Unexpected credentials or destination")
        # Initialization GET, then GET/POST/GET for each question.
        step = self.gets + self.posts
        if step % 3 == 2:
            try:
                body = canonical(json.loads(request.content, object_pairs_hook=_object))
            except (ValueError, RecursionError) as exc:
                raise RuntimeError("Invalid outgoing JSON") from exc
            if (
                self.posts >= 18
                or request.method != "POST"
                or request.url != self.chat
                or body != self.expected[self.posts]
            ):
                raise RuntimeError("Unexpected chat request")
            self.posts += 1
        else:
            if (
                self.gets >= 37
                or request.method != "GET"
                or request.url != self.tags
                or request.content
            ):
                raise RuntimeError("Unexpected catalog request")
            self.gets += 1
