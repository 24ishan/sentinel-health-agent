"""Explicit, loop-local legacy LangChain composition. No runtime default switch."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass, replace
from math import isfinite

import httpx
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage
from langchain_ollama import ChatOllama, OllamaEmbeddings, OllamaLLM
from ollama import RequestError, ResponseError

from .accounting import Count, Outcome, Request, Source
from .budget import ModelUnavailable, budget_expired, model_deadline
from .contracts import Model
from .execution import Gateway, Policy, Route

logger = logging.getLogger("sentinel_health_agent.gateway")
_LIMIT = 90.0
_GENERATION = {"llama3.2": Model.LLAMA_BASE, "llama3.2:latest": Model.LLAMA}
_EMBEDDING = {
    "nomic-embed-text": Model.NOMIC_BASE,
    "nomic-embed-text:latest": Model.NOMIC,
}


@dataclass(slots=True)
class _Failure:
    # Only a sanitized classification crosses the provider-task boundary.
    kind: type[Exception] = RuntimeError


_failure = ContextVar[_Failure]("legacy_failure")


def _count(value):
    return (
        Count(Source.REPORTED, value) if type(value) is int and value >= 0 else Count()
    )


def _reported(obs, profiles, metadata, usage=None):
    obs.dispatched = True
    actual = metadata.get("model")
    if actual is not None:
        if type(actual) is not str or actual not in profiles:
            raise ValueError("Unexpected model profile")
        obs.effective = profiles[actual]
    usage = usage or {}
    obs.input_tokens = _count(
        metadata.get("prompt_eval_count", usage.get("input_tokens"))
    )
    if profiles is _GENERATION:
        obs.output_tokens = _count(
            metadata.get("eval_count", usage.get("output_tokens"))
        )
    duration = metadata.get("total_duration")
    if type(duration) is int and 0 <= duration < 2**63:
        obs.provider_seconds = duration / 1_000_000_000


async def _classified(call, payload, obs):
    try:
        return await call(payload, obs)
    except httpx.TimeoutException:
        raise TimeoutError from None
    except httpx.NetworkError:
        _failure.get().kind = ModelUnavailable
    except ConnectionError:
        _failure.get().kind = ConnectionError
    except (ResponseError, httpx.HTTPStatusError) as exc:
        status = (
            exc.status_code
            if isinstance(exc, ResponseError)
            else exc.response.status_code
        )
        _failure.get().kind = (
            ModelUnavailable if status in (408, 429, 502, 503, 504) else ValueError
        )
    except (RequestError, ValueError, httpx.HTTPError):
        _failure.get().kind = ValueError
    except (RuntimeError, OSError):
        raise
    except Exception:
        _failure.get().kind = TypeError
    raise RuntimeError("Provider failure")


class LegacyGateway(Embeddings):
    """One owner for text/chat generation and the async PGVectorStore boundary."""

    def __init__(
        self,
        *,
        host: str,
        generation: str | None,
        embedding: str,
        measure: Callable[[Request], None] | None = None,
    ):
        if (
            generation is not None and generation not in _GENERATION
        ) or embedding not in _EMBEDDING:
            raise ValueError("Unsupported legacy gateway model profile")
        try:
            url = httpx.URL(host)
        except (TypeError, httpx.InvalidURL):
            raise ValueError("Invalid model endpoint") from None
        if (
            url.scheme not in ("http", "https")
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
        ):
            raise ValueError("Invalid model endpoint")
        self._host = host
        self._generation = generation
        self._embedding = embedding
        self._measure = measure
        self._clients = {}
        self._resources = AsyncExitStack()
        self._closing = None
        self._closed = False
        policy = Policy(active=2, waiting=2, attempt_seconds=_LIMIT)
        self._generate = None
        if generation is not None:
            self._generate = Gateway(
                Route(_GENERATION[generation], self._generate_call, sequential=False),
                policy,
            )
        self._embed = Gateway(
            Route(
                _EMBEDDING[embedding],
                self._embed_call,
                dimension=768,
                sequential=False,
                legacy_unpinned=True,
            ),
            policy,
        )

    def check_embedding(self, host, model):
        if host != self._host or model != self._embedding:
            raise ValueError("Incompatible embedding configuration")

    def check_generation(self, model):
        if model != self._generation or self._generate is None:
            raise ValueError("Incompatible generation configuration")

    def _client(self, cls):
        if self._closed:
            raise ConnectionError("Gateway closed")
        if cls not in self._clients:
            options = {}
            if cls is not OllamaEmbeddings:
                options["cache"] = False
            if cls is ChatOllama:
                options.update(temperature=0.1, num_predict=512)
            model = cls(
                model=self._embedding if cls is OllamaEmbeddings else self._generation,
                base_url=self._host,
                validate_model_on_init=False,
                client_kwargs=dict(
                    # Ollama 0.6.1 uses OLLAMA_API_KEY for missing or empty
                    # Authorization, independently of HTTPX trust_env.
                    headers={"authorization": "disabled"},
                    timeout=httpx.Timeout(_LIMIT, connect=10, pool=10),
                    trust_env=False,
                    follow_redirects=False,
                ),
                **options,
            )
            # Neither client may retain or send the construction-only header.
            sync_client = model._client._client
            async_client = model._async_client._client
            self._resources.callback(sync_client.close)
            self._resources.push_async_callback(async_client.aclose)
            for client in (sync_client, async_client):
                client.headers.pop("authorization", None)
            self._clients[cls] = model
        return self._clients[cls]

    async def _generate_call(self, payload, obs):
        return await _classified(self._invoke, payload, obs)

    async def _invoke(self, payload, obs):
        if isinstance(payload, str):
            llm = self._client(OllamaLLM)
            obs.begin()
            response = await llm.agenerate([payload])
            generation = response.generations[0][0]
            _reported(obs, _GENERATION, generation.generation_info or {})
            return generation.text
        bound, messages = payload
        obs.begin()
        answer = await bound.ainvoke(messages)
        if not isinstance(answer, AIMessage):
            raise ValueError("Invalid chat response")
        _reported(obs, _GENERATION, answer.response_metadata, answer.usage_metadata)
        return answer

    async def _embed_call(self, texts, obs):
        return await _classified(self._vectors, texts, obs)

    async def _vectors(self, texts, obs):
        model = self._client(OllamaEmbeddings)
        obs.output_tokens = Count(Source.NA)
        obs.begin()
        # Same SDK arguments as OllamaEmbeddings.aembed_documents, before
        # LangChain selects only the embeddings from the response.
        response = await model._async_client.embed(
            model.model,
            list(texts),
            options=model._default_params,
            keep_alive=model.keep_alive,
        )
        _reported(obs, _EMBEDDING, response)
        vectors = response.embeddings
        if len(vectors) != len(texts) or any(
            len(vector) != 768 or not all(map(isfinite, vector)) for vector in vectors
        ):
            raise ValueError("Invalid legacy embedding response")
        return vectors

    def _publish(self, record):
        if self._measure is not None:
            try:
                self._measure(record)
            except Exception:
                logger.warning("Gateway measurement callback failed")

    async def _run(self, gateway, payload):
        if gateway is None:
            raise ModelUnavailable("Generation unavailable")
        failure = _Failure()
        token = _failure.set(failure)
        try:
            result = await gateway.run(payload, deadline=model_deadline(_LIMIT))
        except asyncio.CancelledError as exc:
            if hasattr(exc, "gateway_record"):
                record = exc.gateway_record
                if budget_expired():
                    # The caller's timeout cancelled the provider await. Keep
                    # the attempt cancellation, attribute the logical timeout.
                    record = replace(record, outcome=Outcome.TIMEOUT)
                self._publish(record)
            raise
        finally:
            _failure.reset(token)
        self._publish(result.record)
        match result.record.outcome:
            case Outcome.SUCCESS:
                return result.value
            case Outcome.TIMEOUT:
                raise TimeoutError("Model deadline exceeded")
            case Outcome.CANCELLED:
                raise asyncio.CancelledError
            case Outcome.REJECTED | Outcome.OVERLOADED:
                raise ModelUnavailable("Model unavailable")
            case _:
                raise failure.kind("Model operation failed")

    async def generate(self, prompt: str) -> str:
        return await self._run(self._generate, prompt)

    def bind_tools(self, tools, host, model):
        self.check_generation(model)
        if host != self._host:
            raise ValueError("Incompatible chat configuration")
        return self._client(ChatOllama).bind_tools(tools)

    async def chat(self, bound, messages) -> AIMessage:
        return await self._run(self._generate, (bound, messages))

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return await self._run(self._embed, tuple(texts))

    async def aembed_query(self, text: str) -> list[float]:
        return (await self.aembed_documents([text]))[0]

    def embed_query(self, text):
        raise NotImplementedError("Use async gateway embeddings")

    def embed_documents(self, texts):
        raise NotImplementedError("Use async gateway embeddings")

    def stop_admission(self):
        if self._generate is not None:
            self._generate.stop_admission()
        self._embed.stop_admission()

    async def aclose(self):
        if self._closing is None:
            self.stop_admission()
            self._closing = asyncio.create_task(self._drain())
        await asyncio.shield(self._closing)

    async def _drain(self):
        if self._generate is not None:
            await self._generate.aclose()
        await self._embed.aclose()
        await self._resources.aclose()
        self._closed = True


def api_models(state) -> LegacyGateway:
    """One model owner per opted-in lifespan, independent of table readiness."""
    if state.model_owner is None:
        from app.utils.config import MEDICAL_EMBEDDING_MODEL, OLLAMA_HOST

        try:
            from app.utils.config import LLM_MODEL
        except ValueError:
            # Upload has always supported embedding-only configuration.
            LLM_MODEL = None
        state.model_owner = state.model_gateway_factory(
            host=OLLAMA_HOST, generation=LLM_MODEL, embedding=MEDICAL_EMBEDDING_MODEL
        )
        if state.model_owner is None:
            raise ValueError("Expected an explicit model gateway")
    return state.model_owner
