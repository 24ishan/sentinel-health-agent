"""Test-only request guard and paired reader loop for the frozen benchmark."""

import asyncio
import json
import math
from uuid import UUID

import httpx

from app.vector_db.registry_query import _single_vector
from tests import retrieval_evaluation as ev

INPUTS = tuple(t for _, t in ev.DOCUMENTS) + tuple(q.text for q in ev.QUESTIONS)
# Each adapter initializes once, then checks the catalog around each POST.
METHODS = ("GET",) + ("GET", "POST", "GET") * 6 + ("GET",) + ("GET", "POST", "GET") * 18
LABELS = {UUID(int=i): label for i, (label, _) in enumerate(ev.DOCUMENTS, 1)}


def opted_in(env):
    return (
        env.get("SENTINEL_TEST_PG17") == "1"
        and env.get("SENTINEL_RETRIEVAL_EVALUATION") == "1"
    )


class RequestGuard:
    def __init__(self, endpoint):
        ev.validate_manifest()
        url = httpx.URL(endpoint)
        if (
            url.scheme != "http"
            or not url.host
            or url.port != 11434
            or url.userinfo
            or url.raw_path != b"/"
            or url.fragment
        ):
            raise ValueError("Explicit authorized HTTP base URL required")
        self.catalog = url.copy_with(path="/api/tags")
        self.embedding = url.copy_with(path="/api/embed")
        self.posts = self.reads = 0

    async def __call__(self, request):
        if request.headers.get("host") != self.catalog.netloc.decode("ascii"):
            raise RuntimeError("Unexpected Host header")
        if any(
            key in request.headers
            for key in ("authorization", "proxy-authorization", "cookie")
        ):
            raise RuntimeError("Credentials prohibited")
        index = self.posts + self.reads
        if index >= len(METHODS) or request.method != METHODS[index]:
            raise RuntimeError("Unexpected request order or exhausted budget")
        if request.method == "GET":
            if request.url != self.catalog or request.content or self.reads >= 50:
                raise RuntimeError("Unexpected catalog request")
            self.reads += 1
            return
        if request.url != self.embedding or self.posts >= 24:
            raise RuntimeError("Unexpected embedding request")
        body = json.loads(request.content)
        expected = {
            "model": ev.EXPECTED.model_name,
            "input": [INPUTS[self.posts]],
            "truncate": False,
        }
        if body != expected or body["truncate"] is not False:
            raise RuntimeError("Expected exact frozen input without truncation")
        self.posts += 1

    def verify_complete(self):
        if (self.posts, self.reads) != (24, 50):
            raise RuntimeError("Incomplete embedding or catalog sequence")


def _key(chunk):
    return LABELS[chunk.document_id], chunk.ordinal


async def evaluate(provider, dense, hybrid, verify_dense):
    """Run sequentially. Abort on the first incomplete or inconsistent pair."""
    ev.validate_manifest()
    dense_ids, hybrid_ids, ranks, details = {}, {}, {}, {}
    dense_calls = hybrid_calls = 0
    for q in ev.QUESTIONS:
        async with asyncio.timeout(60):
            if provider.identity != ev.EXPECTED:
                raise RuntimeError("Unexpected query identity")
            response = await provider.embed((q.text,))
            if provider.identity != ev.EXPECTED:
                raise RuntimeError("Query identity changed")
            vector = _single_vector(response)
            dense_calls += 1
            hits = await dense.search(vector, ev.EXPECTED, limit=6)
            verify_dense(hits, vector)
            hybrid_calls += 1
            fused = await hybrid.search(q.text, vector, ev.EXPECTED, limit=6)

        dense_ids[q.id] = tuple(map(_key, hits))
        hybrid_ids[q.id] = tuple(_key(h.chunk) for h in fused)
        ranks[q.id] = tuple(h.lexical_rank for h in fused)
        lexical = ev.lexical_ranking(hybrid_ids[q.id], ranks[q.id])
        for hit in fused:
            rank = hit.dense_rank
            if (
                type(rank) is not int
                or not 1 <= rank <= 6
                or hits[rank - 1] != hit.chunk
            ):
                raise RuntimeError("Hybrid citation, distance or dense rank mismatch")
            expected = 1 / (60 + rank)
            if hit.lexical_rank is not None:
                expected += 1 / (60 + hit.lexical_rank)
            if not math.isclose(hit.fusion_score, expected, rel_tol=0, abs_tol=1e-14):
                raise RuntimeError("Unexpected RRF score")
        if list(fused) != sorted(
            fused, key=lambda h: (-h.fusion_score, h.chunk.document_id)
        ):
            raise RuntimeError("Unexpected hybrid order")
        details[q.id] = {
            "dense": dense_ids[q.id],
            "lexical": lexical,
            "hybrid": [
                {
                    "chunk": _key(h.chunk),
                    "dense_rank": h.dense_rank,
                    "lexical_rank": h.lexical_rank,
                    "cosine_distance": h.chunk.cosine_distance,
                    "fusion_score": h.fusion_score,
                }
                for h in fused
            ],
        }
    return ev.compare(dense_ids, hybrid_ids, ranks) | {
        "rankings": details,
        "reader_calls": {"dense": dense_calls, "hybrid": hybrid_calls},
    }
