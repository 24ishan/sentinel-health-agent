"""Explicit, synthetic-only Ollama comparison. No database or vector persistence."""

import argparse
import asyncio
import math
from time import perf_counter

import httpx
from ollama import AsyncClient

from app.vector_db.ollama_embedding_provider import OllamaEmbeddingProvider
from app.vector_db.registry_ingestion import EmbeddingIdentity
from app.vector_db.registry_staging import _float32

EXPECTED = EmbeddingIdentity(
    "ollama",
    "nomic-embed-text:latest",
    "0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f",
    768,
)

# Frozen before C1. Reuse these texts and single relevance labels unchanged.
DOCUMENTS = (
    (
        "D1",
        "Visitors collect temporary badges from the reception desk beside the north entrance.",
    ),
    (
        "D2",
        "Staff access cards are replaced at the security office inside the south entrance.",
    ),
    (
        "D3",
        "The Aster portable monitor docks in Bay 4 of the equipment room. Its docking cradle recharges the battery.",
    ),
    (
        "D4",
        "Aster monitor data exports are stored as CSV files on the blue maintenance workstation.",
    ),
    (
        "D5",
        "The Nova thermometer's calibration certificate is filed in the green maintenance binder on Shelf 2.",
    ),
    (
        "D6",
        "The Nova thermometer's spare batteries are stored in Drawer 7 of the equipment cabinet.",
    ),
)
QUESTIONS = (
    ("Q1", "Where does a guest obtain a temporary entry badge?", "D1"),
    ("Q2", "Which office handles replacing employee entry cards?", "D2"),
    ("Q3", "Where can the Aster monitor be left to restore its charge?", "D3"),
    ("Q4", "Where are the monitor's exported records saved, and in what format?", "D4"),
    ("Q5", "Which binder holds the Nova thermometer's calibration paperwork?", "D5"),
    ("Q6", "Where can I find replacement power cells for the Nova thermometer?", "D6"),
)


def cosine_distance(left, right):
    dot = math.fsum(x * y for x, y in zip(left, right, strict=True))
    return 1.0 - dot / (math.hypot(*left) * math.hypot(*right))


def report(strategy, documents, questions):
    ranks = []
    for (qid, _, expected), query in zip(QUESTIONS, questions, strict=True):
        # Ascending document ID breaks exact distance ties.
        ranked = sorted(
            (cosine_distance(query, vector), doc_id)
            for (doc_id, _), vector in zip(DOCUMENTS, documents, strict=True)
        )
        ids = [doc_id for _, doc_id in ranked]
        rank = ids.index(expected) + 1
        ranks.append(rank)
        print(strategy, qid, expected, "rank", rank, "top three", *ids[:3])
    mrr = math.fsum(1 / rank for rank in ranks) / len(ranks)
    print(f"{strategy} top-1={ranks.count(1)}/{len(ranks)} MRR={mrr:.6f}")


async def run(endpoint):
    start = perf_counter()
    for vector, expected in [((1, 0), 0), ((0, 1), 1), ((-1, 0), 2)]:
        if cosine_distance((1, 0), vector) != expected:
            raise RuntimeError("Cosine sanity check failed")

    url = httpx.URL(endpoint)
    if (
        url.scheme != "http"
        or not url.host
        or url.port != 11434
        or url.userinfo
        or url.raw_path != b"/"
        or url.fragment
    ):
        raise ValueError("Supply the authorized HTTP base URL with explicit port 11434")

    async def guard(request):
        if (
            request.url.copy_with(path="/") != url.copy_with(path="/")
            or "authorization" in request.headers
        ):
            raise RuntimeError("Unexpected request destination or credentials")
        if (request.method, request.url.path) not in {
            ("GET", "/api/tags"),
            ("POST", "/api/embed"),
        }:
            raise RuntimeError("Unexpected Ollama operation")

    client = AsyncClient(
        host=endpoint,
        timeout=httpx.Timeout(60, connect=10, write=10, pool=10),
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [guard]},
    )
    # The pinned Ollama client owns an HTTPX client without a public close method.
    async with client._client, asyncio.timeout(180):
        provider = OllamaEmbeddingProvider(client, EXPECTED)
        async with asyncio.timeout(60):
            await provider.initialize()
        print("Initialized", provider.identity)
        docs = tuple(text for _, text in DOCUMENTS)
        queries = tuple(text for _, text, _ in QUESTIONS)
        for strategy, doc_prefix, query_prefix in (
            ("raw", "", ""),
            ("paired", "search_document: ", "search_query: "),
        ):
            batches = []
            for label, prefix, texts in (
                ("documents", doc_prefix, docs),
                ("questions", query_prefix, queries),
            ):
                before = perf_counter()
                async with asyncio.timeout(60):
                    response = await provider.embed(tuple(prefix + t for t in texts))
                if provider.identity != EXPECTED or len(response) != len(texts):
                    raise RuntimeError("Embedding identity or cardinality mismatch")
                batches.append(tuple(_float32(v) for v in response))
                print(strategy, label, len(response), f"{perf_counter() - before:.3f}s")
            report(strategy, *batches)
    elapsed = perf_counter() - start
    print(f"Client closed={client._client.is_closed}, elapsed={elapsed:.3f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    asyncio.run(run(parser.parse_args().endpoint))
