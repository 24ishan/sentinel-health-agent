"""Sequential evidence selection with a caller-owned Ollama 0.6.1 client."""

import asyncio

from ollama import AsyncClient

from app.vector_db.ollama_embedding_provider import _check_timeouts
from app.vector_db.registry_answer import EvidenceValidationError

MODEL = "llama3.2:latest"
DIGEST = "a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72"


def chat_parameters(instructions: str, data: str) -> dict:
    # RegistryAnswer remains authoritative for status consistency and quotations.
    selection = {
        "type": "object",
        "properties": {
            "source_id": {"type": "string", "enum": [f"E{i}" for i in range(1, 7)]},
            "quote": {"type": "string", "minLength": 1},
        },
        "required": ["source_id", "quote"],
        "additionalProperties": False,
    }
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": data},
        ],
        "stream": False,
        "format": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["answer", "abstain"]},
                "evidence": {"type": "array", "items": selection, "maxItems": 6},
            },
            "required": ["status", "evidence"],
            "additionalProperties": False,
        },
        "options": {
            "temperature": 0.0,
            "seed": 42,
            "num_predict": 512,
            "num_ctx": 8192,
        },
    }


class OllamaEvidenceGenerator:
    def __init__(self, client: AsyncClient) -> None:
        self._client = client
        self._ready = False
        self._check_client()

    def _check_client(self) -> None:
        _check_timeouts(self._client)
        transport = self._client._client
        if (
            transport.follow_redirects
            or transport.trust_env
            or transport.auth
            or transport.base_url.userinfo
            or transport.cookies
            or any(
                k in transport.headers
                for k in ("authorization", "proxy-authorization", "cookie")
            )
        ):
            raise ValueError("Require isolated client without redirects or credentials")

    async def _verify(self) -> None:
        self._check_client()
        catalog = await self._client.list()
        if [m.digest for m in catalog.models if m.model == MODEL] != [DIGEST]:
            raise RuntimeError("Missing, ambiguous or changed generation model")

    async def initialize(self) -> None:
        self._ready = False
        async with asyncio.timeout(60):
            await self._verify()
        self._ready = True

    async def __call__(self, instructions: str, data: str) -> str:
        return await self._generate(instructions, data, None)

    async def _generate(self, instructions: str, data: str, observer):
        if not self._ready:
            raise RuntimeError("Explicit generator initialization required")
        self._ready = False
        async with asyncio.timeout(90):
            await self._verify()
            self._check_client()
            if observer is not None:
                observer.begin()
            response = await self._client.chat(**chat_parameters(instructions, data))
            if observer is not None:
                observer.received(response)
            await self._verify()
        if response.model != MODEL:
            raise RuntimeError("Unverified chat response model")
        self._ready = True
        if observer is not None:
            observer.verified()
        message = response.message
        if (
            response.done is not True
            or response.done_reason != "stop"
            or message.role != "assistant"
            or message.tool_calls
            or message.tool_name
            or message.images
            or message.thinking
            or not isinstance(message.content, str)
        ):
            raise EvidenceValidationError("Incomplete or unexpected assistant message")
        return message.content
