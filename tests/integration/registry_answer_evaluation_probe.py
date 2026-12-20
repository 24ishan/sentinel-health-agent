"""Explicit generation-only evaluation. Requires separate runtime authorization."""

import asyncio
import json
import os

import httpx
import pytest
from ollama import AsyncClient

from app.vector_db.ollama_evidence_generator import (
    DIGEST,
    MODEL,
    OllamaEvidenceGenerator,
)
from tests.answer_evaluation import RequestGuard, evaluate


@pytest.mark.skipif(
    os.getenv("SENTINEL_ANSWER_EVALUATION") != "1",
    reason="Explicit answer evaluation opt-in required",
)
def test_controlled_answers():
    if os.getenv("OLLAMA_HOST") or os.getenv("OLLAMA_API_KEY"):
        raise RuntimeError("Unset Ollama environment credentials and host")
    endpoint = os.environ["SENTINEL_PROBE_ENDPOINT"]
    guard = RequestGuard(endpoint)

    async def run():
        client = AsyncClient(
            host=endpoint,
            timeout=httpx.Timeout(60, connect=10, write=10, pool=10),
            follow_redirects=False,
            trust_env=False,
            event_hooks={"request": [guard]},
        )
        try:
            async with client._client, asyncio.timeout(600):
                generator = OllamaEvidenceGenerator(client)
                await generator.initialize()
                report = await evaluate(generator)
                if (guard.posts, guard.gets) != (18, 37):
                    raise RuntimeError("Incomplete request schedule")
        finally:
            closed = client._client.is_closed
            print("POST", guard.posts, "GET", guard.gets, "closed", closed)
            if not closed:
                raise RuntimeError("Client cleanup failed")
        print("Verified model", MODEL, DIGEST)
        print(json.dumps(report, sort_keys=True, allow_nan=False))

    asyncio.run(run())
